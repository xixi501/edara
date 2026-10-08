"""Direct whole review: complete originals and a single final adjudication."""
from copy import deepcopy
from .proposal_review_v3 import (BatchedReviewResult, build_materials, source_manifest,
    explicit_relations, prior_findings, validate_final, digest)
from .research_work_policy import FULL_POLICY, admit, validate_progress
from edara.errors import ArtifactValidationError


def direct_body(runner):
    return dict(input_mode='full', source_manifest=runner.manifest, sources=runner.sources,
        required_relations=explicit_relations(runner.sources),
        previous_findings=prior_findings(runner.sources), evidence_ids=runner.evidence_ids)


def direct_result(runner, body):
    ids = list(runner.by_id)
    final = runner.call('final', ids, body, lambda p: validate_final(
        p, runner.sources, [], [], runner.evidence_ids, original_ids=ids))
    dossier = dict(schema_version='edara.proposal-review-dossier/v3',
        implementation=runner.implementation, root_sha256=runner.root,
        input_mode='full', selection_reason='complete_final_request_fits',
        work_policy=deepcopy(runner.work_policy), frozen_inputs=runner.inputs,
        sources=runner.sources, attempts=runner.attempts, extra_calls=len(runner.attempts)-1,
        final_response=final, final_receipt_sha256=digest(runner.receipts[-1]))
    validate_direct(dossier)
    return BatchedReviewResult(final['issues'], tuple(runner.receipts), tuple(runner.usages), dossier)


def validate_direct(value):
    fields = {'schema_version','implementation','root_sha256','input_mode','selection_reason',
        'work_policy','frozen_inputs','sources','attempts','extra_calls','final_response','final_receipt_sha256'}
    try:
        if (set(value) != fields or value['schema_version'] != 'edara.proposal-review-dossier/v3'
                or value['implementation'] != 'proposal-review/v5' or value['work_policy'] != FULL_POLICY
                or value['input_mode'] != 'full' or value['selection_reason'] != 'complete_final_request_fits'
                or value['sources'] != build_materials(value['frozen_inputs'], whole_fields=True)
                or value['root_sha256'] != digest(dict(implementation=value['implementation'], frozen_inputs=value['frozen_inputs']))):
            raise ValueError('Direct review changed its complete source authority.')
        ids = [s['source_id'] for s in value['sources']]
        evidence = [e['evidence_id'] for e in value['frozen_inputs']['evidence_view'].get('evidence', [])]
        validate_final(value['final_response'], value['sources'], [], [], evidence, original_ids=ids)
        attempts = value['attempts']
        if not attempts or value['extra_calls'] != len(attempts)-1:
            raise ValueError('Direct review call accounting differs.')
        for ordinal, row in enumerate(attempts):
            validate_progress(row['work_progress'])
            admit(row['work_progress'], attempts[:ordinal])
            if (set(row) != {'ordinal','node_id','kind','attempt','call_id','prompt_sha256',
                    'receipt_sha256','status','error','payload_sha256','work_progress'}
                    or row['ordinal'] != ordinal or row['attempt'] != ordinal+1
                    or row['node_id'] != 'final/' + digest(ids) or row['kind'] != 'final'
                    or row['status'] != ('completed' if ordinal == len(attempts)-1 else row['status'])
                    or ordinal < len(attempts)-1 and row['status'] not in {'invalid','truncated'}):
                raise ValueError('Direct review changed its final work or call history.')
        if (len({r['call_id'] for r in attempts}) != len(attempts)
                or attempts[-1]['receipt_sha256'] != value['final_receipt_sha256']
                or attempts[-1]['payload_sha256'] != digest(value['final_response'])):
            raise ValueError('Direct review does not bind its actual final receipt and response.')
    except (KeyError, TypeError, ValueError) as exc:
        raise ArtifactValidationError(str(exc)) from exc
    return deepcopy(value)
