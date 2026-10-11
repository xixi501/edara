"""Source-complete, journal-replayable batched scientific Proposal review.

Reading and coverage calls never approve a design. Only the final independent
response supplies the issues used by the existing scientific gate.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import re
import json

from edara.errors import ArtifactValidationError
from .output_feedback import ModelOutputError
from .proposal_composition import PartCapacityUnavailable
from .proposal_contracts import PROPOSAL_REVIEW_RULES
from .store_v2 import StateStoreError
from .skill_contracts import canonical_sha256 as digest
from .proposal_rubrics import effective as effective_rubrics

DOSSIER_SCHEMA = 'edara.proposal-review-dossier/v1'
IMPLEMENTATION = 'proposal-review/v3'
MAX_EXTRA = 12
MAX_ATTEMPTS = 3
MAX_OUTPUT = 32768


@dataclass(frozen=True)
class BatchedReviewResult:
    issues: list
    receipts: tuple
    usages: tuple
    dossier: dict


def _escape(value):
    return str(value).replace('~', '~0').replace('/', '~1')


def build_materials(inputs, *, whole_fields=False):
    """Partition every source at whole fields or identity-bearing objects.

    Identity includes the original JSON path and value hash; no excerpt or
    inferred relevance filtering is allowed. Empty objects/lists remain data.
    """
    result = []
    def visit(value, path, *, list_item=False):
        if isinstance(value, dict) and value and not whole_fields and not (list_item and any(
                key.endswith('_id') and isinstance(item, str)
                for key, item in value.items())):
            for key, child in sorted(value.items()):
                visit(child, path + '/' + _escape(key))
        elif isinstance(value, list) and value:
            for index, child in enumerate(value):
                visit(child, path + '/' + str(index), list_item=True)
        else:
            sha = digest(value)
            result.append(dict(source_id=digest(dict(path=path, sha256=sha)),
                               path=path, sha256=sha, value=deepcopy(value)))
    for key, value in sorted(inputs.items()):
        if whole_fields and isinstance(value, dict) and value:
            for field, child in sorted(value.items()):
                visit(child, '/' + _escape(key) + '/' + _escape(field))
        else:
            visit(value, '/' + _escape(key))
    return result


def global_source_ids(sources):
    # Scientific definitions are repeated at adjudication in full, even when
    # their size forces a capacity stop. Other fields still enter the dossier.
    roots = ('/candidate/', '/method/', '/research_goal/', '/research_goal_sources/', '/experiment_commitment/',
             '/execution_preflight/', '/experiment/analysis_plan/',
             '/experiment/measurements/', '/experiment/metrics/',
             '/experiment/success_rule', '/experiment/failure_interpretation',
             '/experiment/inconclusive_interpretation', '/experiment/research_question',
             '/experiment/claim', '/experiment/stop_conditions/')
    return [s['source_id'] for s in sources if any(
        s['path'].startswith(root) or s['path'] == root.rstrip('/') for root in roots)]


def source_manifest(sources):
    return [{key: row[key] for key in ('source_id', 'path', 'sha256')} for row in sources]


def explicit_relations(sources):
    """Bind exact IDs, references and shared metric definitions across sources."""
    identities = {}
    def tokens(value, key=''):
        if isinstance(value, dict):
            for name, child in value.items():
                yield from tokens(child, name)
        elif isinstance(value, list):
            for child in value:
                yield from tokens(child, key)
        elif isinstance(value, str) and (key.endswith(('_id', '_ids', '_sha256'))
                or key in {'metric', 'metrics', 'depends_on', 'unit', 'unit_of_analysis',
                           'quantity_key', 'produced_by'}):
            yield value
    for source in sources:
        key = next(part for part in reversed(source['path'].split('/')) if not part.isdigit())
        for token in set(tokens(source['value'], key)):
            identities.setdefault(token, []).append(source['source_id'])
    rows = []
    for token, ids in sorted(identities.items()):
        if len(set(ids)) > 1:
            row = dict(source_ids=sorted(set(ids)), reason='Shared explicit identity or definition: ' + token)
            rows.append(dict(relation_id=digest(row), **row))
    return rows


def _exact(value, fields, message):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ModelOutputError(message)


def _ids(value, allowed, *, complete=False, nonempty=False):
    if (not isinstance(value, list) or any(not isinstance(v, str) for v in value)
            or len(value) != len(set(value)) or not set(value) <= set(allowed)
            or complete and set(value) != set(allowed) or nonempty and not value):
        raise ModelOutputError('Review source coverage or reference differs from its frozen catalog.')


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ModelOutputError('Review claims and dispositions require explicit nonempty text.')


def _finding(value, evidence_ids):
    extra = ()
    if isinstance(value,dict) and 'criterion_id' in value:
        from .proposal_rubrics_review import FINDING_FIELDS, validate_finding
        validate_finding(value)
        extra = tuple(FINDING_FIELDS)
    _exact(value, ('rule_id', 'evidence_ids', 'message') + extra, 'Invalid scientific finding fields.')
    if not isinstance(value['rule_id'], str) or value['rule_id'] not in PROPOSAL_REVIEW_RULES:
        raise ModelOutputError('Scientific finding uses an unknown review rule.')
    _ids(value['evidence_ids'], evidence_ids)
    _text(value['message'])
    from .proposal_contracts import build_proposal_issue_from_finding
    build_proposal_issue_from_finding(value, candidate_sha256='0' * 64)


def _relations(value, source_ids):
    if not isinstance(value, list):
        raise ModelOutputError('Required cross-source checks must be a list.')
    for row in value:
        _exact(row, ('source_ids', 'reason'), 'Invalid cross-source check.')
        _ids(row['source_ids'], source_ids, nonempty=True)
        if len(row['source_ids']) < 2:
            raise ModelOutputError('A cross-source check requires at least two original sources.')
        _text(row['reason'])


def validate_reading(payload, ids, all_ids, evidence_ids):
    _exact(payload, ('records', 'required_relations'), 'Reading records cannot issue local approval.')
    if not isinstance(payload['records'], list):
        raise ModelOutputError('Reading requires a record for each source.')
    _ids([row.get('source_id') for row in payload['records'] if isinstance(row, dict)], ids, complete=True)
    if len(payload['records']) != len(ids):
        raise ModelOutputError('Reading records omit or duplicate original sources.')
    for row in payload['records']:
        _exact(row, ('source_id', 'assessment', 'limitations', 'counterevidence', 'open_questions', 'findings'),
               'Reading record fields differ.')
        _text(row['assessment'])
        for field in ('limitations', 'counterevidence', 'open_questions'):
            if not isinstance(row[field], list):
                raise ModelOutputError('Reading qualifications must be explicit lists.')
            for text in row[field]:
                _text(text)
        if not isinstance(row['findings'], list):
            raise ModelOutputError('Reading findings must be a list.')
        for finding in row['findings']:
            _finding(finding, evidence_ids)
    _relations(payload['required_relations'], all_ids)


def validate_coverage(payload, ids, all_ids):
    _exact(payload, ('checked_source_ids', 'omissions', 'required_relations'), 'Invalid independent coverage response.')
    _ids(payload['checked_source_ids'], ids, complete=True)
    if not isinstance(payload['omissions'], list):
        raise ModelOutputError('Coverage omissions must be a list.')
    for row in payload['omissions']:
        _exact(row, ('source_ids', 'message'), 'Invalid coverage omission.')
        _ids(row['source_ids'], ids, nonempty=True)
        _text(row['message'])
    _relations(payload['required_relations'], all_ids)


def validate_cross(payload, relations, ids, evidence_ids):
    _exact(payload, ('checked_relation_ids', 'findings', 'unresolved_source_ids', 'assessment'),
           'Invalid joint source check response.')
    _ids(payload['checked_relation_ids'], [r['relation_id'] for r in relations], complete=True)
    _ids(payload['unresolved_source_ids'], ids)
    _text(payload['assessment'])
    if not isinstance(payload['findings'], list):
        raise ModelOutputError('Cross-source findings must be a list.')
    for row in payload['findings']:
        _exact(row, ('source_ids', 'finding'), 'Invalid sourced cross-source finding.')
        _ids(row['source_ids'], ids, nonempty=True)
        _finding(row['finding'], evidence_ids)


def prior_findings(sources):
    """Carry original reviewer objections into mandatory final dispositions.

    This inventory is deterministic, so two readers returning empty findings
    cannot erase the structured objections already present in review history.
    """
    found = {}
    def add(value, source_id):
        if isinstance(value, str):
            value = {'message': value}
        if not isinstance(value, dict) or not isinstance(value.get('message'), str) or not value['message'].strip():
            return
        key = digest(value)
        found.setdefault(key, dict(value=deepcopy(value), source_ids=set()))['source_ids'].add(source_id)
    def visit(value, source_id):
        if isinstance(value, dict):
            if 'issue_id' in value and 'message' in value:
                add(value, source_id)
            for key, child in value.items():
                if key in {'issues', 'original_issues', 'findings'} and isinstance(child, list):
                    for finding in child:
                        add(finding, source_id)
                else:
                    visit(child, source_id)
        elif isinstance(value, list):
            for child in value:
                visit(child, source_id)
    for source in sources:
        if source['path'].split('/')[1] not in {'review_history', 'research_feedback', 'revision_feedback',
                                             'direction_feedback', 'evidence_feedback'}:
            continue
        if any(part in {'issues', 'original_issues', 'findings'} for part in source['path'].split('/')):
            add(source['value'], source['source_id'])
        visit(source['value'], source['source_id'])
    result = []
    for key, row in sorted(found.items()):
        original = row['value']
        proposal = all(k in original for k in ('rule_id', 'evidence_ids', 'message'))
        finding = {k: original[k] for k in ('rule_id', 'evidence_ids', 'message')} if proposal else original
        if proposal and 'criterion_id' in original:
            finding.update({k: original[k] for k in ('criterion_id', 'locations', 'required_change')})
        ids = sorted(row['source_ids'])
        result.append(dict(finding_id=digest(dict(origin='prior_review', original_sha256=key, source_ids=ids)),
            source_ids=ids, finding=deepcopy(finding), original_finding=original, legacy_finding=not proposal))
    return result


def sourced_findings(readings, checks, *, sources=()):
    result = prior_findings(sources)
    for reading in readings:
        for record in reading['records']:
            for finding in record['findings']:
                row = dict(source_ids=[record['source_id']], finding=finding)
                result.append(dict(finding_id=digest(dict(origin='reading', ordinal=len(result), **row)), **row))
    for check in checks:
        for row in check['findings']:
            result.append(dict(finding_id=digest(dict(origin='cross_check', ordinal=len(result), **row)), **row))
    return result


def validate_final(payload, sources, readings, checks, evidence_ids, *, original_ids=None):
    from .design_context_coverage import validate_batched_final
    _exact(payload, ('issues', 'coverage', 'finding_dispositions'), 'Final review requires issues, coverage and finding dispositions.')
    if not isinstance(payload['issues'], list):
        raise ModelOutputError('Final review issues must be a list.')
    for finding in payload['issues']:
        _finding(finding, evidence_ids)
    if len({digest(f) for f in payload['issues']}) != len(payload['issues']):
        raise ModelOutputError('Final review must not duplicate an identical blocking finding.')
    findings = sourced_findings(readings, checks, sources=sources)
    validate_batched_final(payload, source_ids=[s['source_id'] for s in sources], findings=findings,
        unresolved_ids=sorted({s for check in checks for s in check['unresolved_source_ids']}))
    if original_ids is not None and any(not set(d['source_ids']) <= set(original_ids)
            for d in payload['finding_dispositions']):
        raise ModelOutputError('Final finding resolution requires original text; request the missing source for rereading.')


def validate_reread(payload, source_ids, available):
    _exact(payload, ('reread_request',), 'Original-text reread request fields differ.')
    row = payload['reread_request']
    _exact(row, ('source_ids', 'reason'), 'Original-text reread request requires exact source IDs and reason.')
    _ids(row['source_ids'], source_ids, nonempty=True)
    _text(row['reason'])
    if not set(row['source_ids']) - set(available):
        raise ModelOutputError('Reread request must identify original sources missing from the current final input.')


def _contract(kind):
    finding = '{rule_id, evidence_ids: list of supplied Evidence IDs, message: specific supported objection}'
    relation = '{source_ids: at least two catalog source IDs, reason: exact scientific relationship to inspect jointly}'
    shared = dict(allowed_rules=sorted(PROPOSAL_REVIEW_RULES))
    if kind == 'read':
        return dict(shared, records='Exactly one {source_id, assessment: nonempty text, limitations: string list, '
            'counterevidence: string list, open_questions: string list, findings: list of ' + finding + '} per supplied source.',
            required_relations='List of ' + relation)
    if kind == 'coverage':
        return dict(checked_source_ids='Each supplied original source ID exactly once.',
            omissions='List of {source_ids, message} describing missing limitations, counterevidence, definitions or findings.',
            required_relations='List of ' + relation)
    if kind == 'cross':
        return dict(shared, checked_relation_ids='Each requested relation ID exactly once.',
            findings='List of {source_ids, finding: ' + finding + '}', unresolved_source_ids='Source IDs with unresolved conflicts.',
            assessment='Explicit scientific assessment of all requested relationships and shared definitions.')
    return dict(shared, alternative_reread_request='If necessary original text is absent, return ONLY '
        '{reread_request:{source_ids:nonempty list of exact catalog IDs not yet present as original sources, reason:scientific need}}. '
        'This is not a verdict and consumes the same final-work-unit attempt allowance.', issues='List of ' + finding,
        coverage=dict(checked_ids='Every source_manifest source_id exactly once.',
            unresolved_ids='All unresolved source IDs. Any unresolved coverage or conflict requires blocking issues.'),
        finding_dispositions='Exactly one {finding_id, status: retained or resolved, issue_indexes: list of zero-based final '
            'issue indexes, source_ids: nonempty list of inspected original source IDs, reason: explicit scientific reason} '
            'per previous finding. Retained findings must reference an identical final issue; for legacy_finding=true '
            'choose the appropriate allowed rule and retain the exact original message. Resolved findings require '
            'a source-grounded reason and no issue_indexes.')


_INSTRUCTIONS = {
    'read': 'Read every supplied original source in full. Record its scientific meaning, limitations, '
        'counterevidence, open questions and supported findings without omission. This is a reading record, not '
        'a partial acceptance. Identify required joint checks by exact source IDs in the complete catalog. '
        'Preserve prior objections and execution constraints. Never infer that unread sources are acceptable.',
    'coverage': 'Independently compare the reading record against every supplied original source in full. '
        'Check omitted or weakened definitions, nonlocal limitations, counterevidence, prior objections and '
        'required joint relationships. IDs alone are not evidence of adequate reading. Report every omission. '
        'Do not issue scientific approval or copy the first reviewer assessment uncritically.',
    'cross': 'Inspect these original sources together for every explicit relationship and reviewer-requested '
        'joint check. Reconcile shared definitions, metrics, decision rules, prior objections and counterevidence. '
        'Record supported findings and unresolved conflicts. This call cannot approve the entire design.',
    'final': 'Make one independent scientific judgment of the whole original objective and complete design. '
        'Use all independently coverage-checked reading records, original global scientific definitions, '
        'cross-source checks and bound original sources. Assess whether the complete design is scientifically '
        'sufficient and executable. Address every prior finding explicitly; retain it as a final issue or '
        'give a source-grounded resolution. An empty issue list requires complete reading, no omissions, '
        'no unchecked relationships and no unresolved conflicts. Empty local finding lists are never approval. '
        'A compact or minimal design must still answer the full frozen question. Never weaken science to fit '
        'an unsupported reference capability or silently discard a rejected result. If you need original text '
        'absent from sources, request its exact source IDs through reread_request before issuing a verdict. '
        'Every finding disposition must reference original sources actually present in this final input.'}


def freeze_inputs(port, inputs):
    saved = getattr(port.model, 'saved_review_inputs', None)
    if callable(saved):
        original = saved()
        if original is not None:
            return original
    frozen = deepcopy(inputs)
    if getattr(port, 'review_version', None) == 'v6':
        from .proposal_rubrics import stage_view
        hook = getattr(port.model, 'proposal_rubrics_materials', None)
        binding = hook() if callable(hook) else None
        if not binding or binding.get('proposal_rubrics') != stage_view(port.rubrics, 'review'):
            raise StateStoreError('Rubrics Review lacks its current native author coverage.')
        frozen.update(deepcopy(binding))
    for name in ('research_goal', 'research_goal_sources', 'direction_feedback', 'revision_feedback', 'evidence_feedback'):
        hook = getattr(port.model, name, None)
        if callable(hook):
            value = hook()
            if value is not None:
                frozen[name] = deepcopy(value)
    if callable(port.review_history):
        frozen['review_history'] = deepcopy(port.review_history())
    if getattr(port, 'review_version', None) == 'v5':
        hook = getattr(port.model, 'dependency_review_history', None)
        if callable(hook):
            frozen['review_history'] = [*frozen.get('review_history', []), *hook()]
    if port.resource_summary is not None:
        frozen['resource_summary'] = deepcopy(port.resource_summary)
    resources = getattr(port.model, 'preparation_resources', None)
    if callable(resources) and (value := resources()) is not None:
        frozen['resource_summary'] = deepcopy(value)
    science = getattr(port.model, 'scientific_materials', None)
    if callable(science) and (value := science()) is not None:
        frozen['scientific_definitions'] = deepcopy(value)
    materials = getattr(port.model, 'preparation_materials', None)
    if callable(materials) and (value := materials()) is not None:
        frozen['preparation_materials'] = deepcopy(value)
    save = getattr(port.model, 'save_review_inputs', None)
    if callable(save):
        save(frozen)
    return frozen


SNAPSHOT_SCHEMA = 'edara.review-input-snapshot/v1'


def saved_review_calls(view, invocation_id):
    from .call_journal import _call_id
    from .output_context import scientific_prompt
    from .store_v2 import ObjectRef
    if invocation_id is None:
        return []
    rows = []
    while True:
        operation = invocation_id + ':model:scientific_reviewer:' + str(len(rows))
        call = view.get('model_calls', _call_id(view.state_ref.run_id, operation))
        if call is None:
            return rows
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        if request['operation_id'] != operation:
            raise StateStoreError('Saved review request has a different operation.')
        rows.append(json.loads(scientific_prompt(view, request)))


def _check_prepared_inputs(view, prepared, frozen):
    from .proposal_rubrics_native import review_binding
    if {k:frozen[k] for k in ('proposal_rubrics','author_coverage') if k in frozen} != review_binding(view, prepared['invocation']):
        raise StateStoreError('Saved review differs from its frozen rules or native author coverage.')
    for field, key in [('candidate', 'candidate_sha256'), ('method', 'method_sha256'),
                       ('experiment', 'experiment_plan_sha256'), ('evidence_view', 'evidence_view_sha256')]:
        ref = view.reference('research_artifacts', prepared['invocation']['inputs'][key])
        if ref is None or frozen.get(field) != view.read_object(ref):
            raise StateStoreError('Saved review material differs from its prepared input.')


def save_review_inputs(store, invocation_id, frozen):
    from .store_v2 import CommitBatch, StateUpdate
    from .task_state import CAPSULE_SCHEMA
    from .contracts import canonical_json_bytes
    view = store.view()
    if view.reference('review_input_snapshots', invocation_id) is not None:
        return
    # Historical calls retain their own source records; do not manufacture a
    # pre-send snapshot after those requests have already been sent.
    if saved_review_calls(view, invocation_id):
        return
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None or prepared['skill_spec']['skill_version'] not in {'v3', 'v4', 'v5', 'v6'}:
        return
    implementation = 'proposal-review/' + prepared['skill_spec']['skill_version']
    row = dict(schema_version=SNAPSHOT_SCHEMA,
        prepared_ref=view.reference('skill_invocations', invocation_id).as_dict(),
        implementation=implementation, frozen_inputs=deepcopy(frozen),
        root_sha256=digest(dict(implementation=implementation, frozen_inputs=frozen)))
    ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(row))
    store.commit(view.state_ref, CommitBatch((StateUpdate('review_input_snapshots', invocation_id, ref),),
        audit_refs=(ref,), reason='freeze_review_inputs'))


def validate_snapshot_transition(view, batch):
    for update in batch.updates:
        if update.collection != 'review_input_snapshots':
            continue
        if view.reference('review_input_snapshots', update.key) is not None:
            raise StateStoreError('Review input snapshot is immutable.')
        row = json.loads(view.read_blob(update.value))
        prepared = view.get('skill_invocations', update.key)
        if (set(row) != {'schema_version', 'prepared_ref', 'implementation', 'frozen_inputs', 'root_sha256'}
                or row['schema_version'] != SNAPSHOT_SCHEMA or prepared is None
                or prepared['invocation']['capability_id'] != 'proposal.design.review'
                or prepared['skill_spec']['skill_version'] not in {'v3', 'v4', 'v5', 'v6'}
                or row['prepared_ref'] != view.reference('skill_invocations', update.key).as_dict()
                or row['implementation'] != 'proposal-review/' + prepared['skill_spec']['skill_version']
                or row['root_sha256'] != digest(dict(implementation=row['implementation'], frozen_inputs=row['frozen_inputs']))
                or saved_review_calls(view, update.key)):
            raise StateStoreError('Review snapshot differs from its original invocation or was saved after sending.')
        _check_prepared_inputs(view, prepared, row['frozen_inputs'])
        from .store_v2 import CommitBatch
        from .model_budget_state import read_model_authorization
        from .native_proposal_state import proposal_review_history
        from .proposal_model_ports import ProposalModelReviewer
        from .research_workspace_v2 import ResearchArtifactReadView
        from .exploration_design import frozen_resources
        invocation = prepared['invocation']
        model = SavedReviewModel(view, invocation, CommitBatch(()))
        reviewer = ProposalModelReviewer(model,
            read_model_authorization(view)['roles']['scientific_reviewer']['identity'],
            review_history=lambda: proposal_review_history(view, update.key),
            resource_summary=frozen_resources(view), review_version=prepared['skill_spec']['skill_version'],
            rubrics=effective_rubrics(view) if prepared['skill_spec']['skill_version']=='v6' else None)
        expected = freeze_inputs(reviewer, bound_review_inputs(view, invocation, ResearchArtifactReadView(view)))
        if row['frozen_inputs'] != expected:
            raise StateStoreError('Review snapshot omitted or changed original scientific inputs.')


def saved_full_inputs(view, invocation_id):
    """Recover sent sources or the single pre-send snapshot for either mode."""
    from .resume_state import current
    if invocation_id is None:
        return None
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] != 'proposal.design.review':
        return None
    snapshot = view.reference('review_input_snapshots', invocation_id)
    if snapshot is not None:
        row = json.loads(view.read_blob(snapshot))
        if (row['prepared_ref'] != view.reference('skill_invocations', invocation_id).as_dict()
                or row['root_sha256'] != digest(dict(implementation=row['implementation'], frozen_inputs=row['frozen_inputs']))):
            raise StateStoreError('Review snapshot binding changed.')
        _check_prepared_inputs(view, prepared, row['frozen_inputs'])
        return deepcopy(row['frozen_inputs'])
    if current(view) is None:
        return None  # Preserve historical audit semantics without a resume binding.
    requests = saved_review_calls(view, invocation_id)
    if not requests:
        return None
    inputs = requests[0].get('inputs', {})
    meta = inputs.get('review_composition', {})
    manifest = inputs.get('source_manifest')
    if manifest is None:
        return None
    collected = {}
    for body in requests:
        values = body['inputs']
        if values['review_composition']['root_sha256'] != meta['root_sha256']:
            raise StateStoreError('Saved review calls changed the scientific input root.')
        for source in values.get('sources', []):
            old = collected.setdefault(source['source_id'], source)
            if old != source:
                raise StateStoreError('Saved review calls disagree about original material.')
    if any(row['source_id'] not in collected for row in manifest):
        # A legacy interrupted prefix may not contain every original. Its caller
        # may reconstruct unchanged inputs, but must match the recorded root.
        return None
    sources = [collected[row['source_id']] for row in manifest]
    frozen = {}
    for source in sources:
        parts = [part.replace('~1', '/').replace('~0', '~') for part in source['path'].split('/')[1:]]
        target = frozen
        for index, part in enumerate(parts):
            key = int(part) if isinstance(target, list) else part
            if isinstance(target, list):
                if key < 0 or key > len(target):
                    raise StateStoreError('Saved review source array has a gap.')
                if len(target) == key:
                    target.append(None)
            if index == len(parts) - 1:
                target[key] = deepcopy(source['value'])
            else:
                if (target[key] if isinstance(target, list) else target.get(key)) is None:
                    target[key] = [] if parts[index + 1].isdigit() else {}
                target = target[key]
    if (build_materials(frozen, whole_fields=meta['implementation'] != 'proposal-review/v3') != sources
            or source_manifest(sources) != inputs['source_manifest']
            or digest(dict(implementation=meta['implementation'], frozen_inputs=frozen)) != meta['root_sha256']):
        raise StateStoreError('Saved complete review material does not match its original source catalog.')
    _check_prepared_inputs(view, prepared, frozen)
    return frozen


def minimum_reading(ids):
    return dict(records=[dict(source_id=i, assessment='x', limitations=[],
        counterevidence=[], open_questions=[], findings=[]) for i in ids], required_relations=[])


def minimum_coverage(ids):
    return dict(checked_source_ids=list(ids), omissions=[], required_relations=[])


def minimum_cross(ids):
    return dict(checked_relation_ids=list(ids), findings=[], unresolved_source_ids=[], assessment='x')


class ReviewRunner:
    def __init__(self, port, frozen_inputs, *, batches=None, cross_batches=None, coverage_batches=None):
        self.port, self.inputs = port, deepcopy(frozen_inputs)
        self.full_first = getattr(port, 'review_version', 'v3') == 'v5'
        self.development = self.full_first or getattr(port, 'review_version', 'v3') == 'v4'
        from .research_work_policy import for_model
        self.work_policy = for_model(port.model) if self.development else None
        if self.development and self.work_policy is None:
            raise StateStoreError('Development Review requires a frozen work policy.')
        self.implementation = 'proposal-review/v5' if self.full_first else 'proposal-review/v4' if self.development else IMPLEMENTATION
        self.sources = build_materials(self.inputs, whole_fields=self.development)
        self.by_id = {s['source_id']: s for s in self.sources}
        self.root = digest(dict(implementation=self.implementation, frozen_inputs=self.inputs))
        self.manifest = source_manifest(self.sources)
        self.evidence_ids = [r['evidence_id'] for r in self.inputs['evidence_view'].get('evidence', [])]
        self.attempts, self.receipts, self.usages = [], [], []
        self.counts = Counter()
        self.batches, self.cross_batches = batches, cross_batches
        self.coverage_batches = coverage_batches
        hook = getattr(port.model, 'saved_review_calls', None)
        self.saved_calls = hook() if callable(hook) else []
        if self.saved_calls and any(r['inputs']['review_composition']['root_sha256'] != self.root for r in self.saved_calls):
            raise StateStoreError('Saved review inputs cannot be reconstructed unchanged; preserve responses without resending.')

    def messages(self, kind, node, body, *, attempt=1, error=None, maximum=None):
        from .proposal_model_ports import _REVIEWER_SYSTEM
        inputs = dict(body, review_composition=dict(implementation=self.implementation,
            root_sha256=self.root, node_id=node, attempt=attempt, ordinal=len(self.attempts),
            role='scientific_reviewer', purpose=kind, counter_owner=node,
            maximum_attempts=MAX_ATTEMPTS, maximum_additional_calls=MAX_EXTRA))
        if self.development:
            from .research_work_policy import request_progress
            meta = inputs['review_composition']
            meta.pop('maximum_attempts'); meta.pop('maximum_additional_calls')
            meta['work_policy'] = deepcopy(self.work_policy)
            # Packet boundaries and assessment wording are not new scientific work.
            duties = (['whole-design'] if kind == 'final' else
                [r['relation_id'] for r in body.get('relations', [])] if kind == 'cross' else
                [r['source_id'] for r in body.get('sources', [])]) or [kind]
            evidence = dict(original_inputs=digest(self.inputs))
            if kind == 'final':
                evidence['available_originals'] = sorted(r['source_id'] for r in body.get('sources', []))
            meta['work_progress'] = request_progress(lineage=digest(self.inputs), role='scientific_reviewer',
                purpose=kind, identities=duties, bindings=evidence, action=(('expand_output/' + str(maximum))
                    if maximum is not None and error == 'provider_output_truncated' else 'repair_format' if error else kind), policy=self.work_policy)
            if maximum is not None:
                meta.update(capacity_policy='shared_cost_only/v1', requested_output_tokens=maximum)
        if error is not None:
            inputs['previous_error'] = error
        instruction = _INSTRUCTIONS[kind]
        if body.get('input_mode') == 'full':
            instruction = ('Read every original source in full and make one independent whole-design scientific judgment. '
                'Jointly check definitions, relationships, counterevidence, execution constraints and historical objections. '
                'Historical bindings describe prior versions; compare them with current bindings and the actual design. '
                'Retain each prior finding as an issue or give a source-grounded resolution. Complete coverage IDs alone '
                'do not establish scientific sufficiency. Return issues, coverage and finding_dispositions.')
        return self.port.prepare_call(system=_REVIEWER_SYSTEM,
            operation='proposal.review.' + kind, contract=_contract(kind), inputs=inputs,
            instruction=instruction, include_context=False)

    def fits(self, kind, node, body):
        from .model_capacity import output_limit
        maximum = output_limit(self.port.model) if self.full_first else None
        messages = self.messages(kind, node, body, maximum=maximum)
        hook = getattr(self.port.model, 'context_fits', None)
        if not callable(hook):
            raise StateStoreError('Batched review requires the actual frozen context constructor.')
        return hook(**messages)

    def partition(self, values, kind, builder):
        batches, start, nodes = [], 0, set()
        for request in self.saved_calls:
            meta = request['inputs']['review_composition']
            if meta['purpose'] != kind or meta['node_id'] in nodes:
                continue
            nodes.add(meta['node_id'])
            rows = request['inputs'].get('relations' if kind == 'cross' else 'sources', [])
            ids = [r['relation_id' if kind == 'cross' else 'source_id'] for r in rows]
            if not set(ids) & set(values):
                continue
            if not ids or values[start:start + len(ids)] != ids:
                raise StateStoreError('Saved review partition differs from the original ordered material.')
            batches.append(ids); start += len(ids)
        while start < len(values):
            def fits(count):
                trial = values[start:start + count]
                body = builder(trial)
                admitted = self.fits(kind, kind + '/' + digest(trial), body)
                if admitted and kind == 'read':
                    admitted = self.fits('coverage', 'coverage/' + digest(trial),
                        dict(body, reading_record=minimum_reading(trial)))
                return admitted
            remaining = len(values) - start
            if fits(remaining):
                batches.append(values[start:])
                break
            if not fits(1):
                raise PartCapacityUnavailable('One complete required review source or relationship exceeds input capacity.')
            low, high = 1, remaining - 1
            while low < high:
                middle = (low + high + 1) // 2
                if fits(middle):
                    low = middle
                else:
                    high = middle - 1
            batches.append(values[start:start + low])
            start += low
        return batches

    def call(self, kind, ids, body, validator):
        from .research_memory import ContextBudgetExceeded
        node = kind + '/' + digest(ids)
        error = None
        previous_capacity = None
        while self.development or self.counts[node] < MAX_ATTEMPTS:
            # Every call except the sole initial final decision is additional.
            # This equivalent total bound also includes all malformed outputs.
            if not self.development and len(self.attempts) >= MAX_EXTRA + 1:
                raise PartCapacityUnavailable('Batched review exhausted twelve additional calls.')
            attempt = self.counts[node] + 1
            from .model_capacity import output_limit
            selected = output_limit(self.port.model, previous=previous_capacity) if self.development else None
            maximum = MAX_OUTPUT if selected is None else selected
            messages = self.messages(kind, node, body, attempt=attempt, error=error, maximum=selected)
            if self.development:
                from .research_work_policy import admit
                progress = json.loads(messages['prompt'])['inputs']['review_composition']['work_progress']
                admit(progress, self.attempts)
            saved = self.saved_calls[len(self.attempts)] if len(self.attempts) < len(self.saved_calls) else None
            if saved is not None:
                proposed = json.loads(messages['prompt'])
                old_meta, new_meta = saved['inputs']['review_composition'], proposed['inputs']['review_composition']
                if (saved['operation'] != proposed['operation'] or any(old_meta[k] != new_meta[k]
                        for k in ('root_sha256', 'node_id', 'purpose', 'attempt'))
                        or saved['inputs'].get('sources') != proposed['inputs'].get('sources')):
                    raise StateStoreError('Saved review belongs to different scientific material or work.')
            if saved is None and not self.port.model.context_fits(**messages):
                raise PartCapacityUnavailable('Complete required review request exceeds its frozen input capacity.')
            payload, status = None, 'completed'
            try:
                payload, receipt, usage = self.port.model.call_proposal_review(**messages, max_tokens=maximum)
                validator(payload)
                if kind == 'final' and 'reread_request' in payload:
                    status = 'reread_requested'
            except ContextBudgetExceeded as exc:
                if exc.management.get('cause') != 'output_truncated':
                    raise
                status, error = 'truncated', 'provider_output_truncated'
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            except (ModelOutputError, ArtifactValidationError) as exc:
                if self.development and isinstance(exc, StateStoreError):
                    raise
                status, error = 'invalid', str(exc)
                receipt, usage = self.port.model.last_receipt, self.port.model.last_usage
            if not isinstance(receipt, dict) or not isinstance(usage, dict):
                raise StateStoreError('Batched review requires the actual receipt for every attempt.')
            calls = getattr(self.port.model, 'call_ids', ())
            if not calls:
                raise StateStoreError('Batched review requires journaled call identities.')
            row = dict(ordinal=len(self.attempts), node_id=node, kind=kind, attempt=attempt,
                call_id=calls[-1], prompt_sha256=digest(messages), receipt_sha256=digest(receipt),
                status=status, error=None if status in {'completed', 'reread_requested'} else error,
                payload_sha256=None if payload is None else digest(payload))
            if self.development:
                row['work_progress'] = deepcopy(progress)
            previous_capacity = dict(status=status, requested_max_tokens=maximum,
                actual_max_tokens=getattr(self.port.model, 'last_request_max_tokens', maximum))
            self.attempts.append(row)
            self.counts[node] = attempt
            self.receipts.append(deepcopy(receipt)); self.usages.append(deepcopy(usage))
            if status in {'completed', 'reread_requested'}:
                return payload
        raise PartCapacityUnavailable('Batched review work unit exhausted three cumulative attempts: ' + node)

    def run(self):
        all_ids = list(self.by_id)
        saved_full = bool(self.saved_calls and self.saved_calls[0]['inputs'].get('input_mode') == 'full')
        if self.full_first and self.batches is None and (not self.saved_calls or saved_full):
            from .proposal_review_full import direct_body, direct_result
            body = direct_body(self)
            if saved_full or self.fits('final', 'final/' + digest(all_ids), body):
                return direct_result(self, body)
        def read_body(ids):
            return dict(source_manifest=self.manifest, sources=[self.by_id[i] for i in ids], evidence_ids=self.evidence_ids)
        batches = self.batches if self.batches is not None else self.partition(all_ids, 'read', read_body)
        if [i for batch in batches for i in batch] != all_ids or any(not batch for batch in batches):
            raise StateStoreError('Review batches do not cover the complete ordered material catalog.')
        # Count every already-known phase before spending the first call. New
        # scientific relationships requested by readers can only add work and
        # are checked against the remaining allowance after those responses.
        known_relations = sorted(explicit_relations(self.sources), key=lambda r: r['relation_id'])
        known_by_id = {r['relation_id']: r for r in known_relations}
        minimum_readings = [minimum_reading(ids) for ids in batches]
        def known_cross_body(ids):
            selected = [known_by_id[i] for i in ids]
            source_ids = {s for r in selected for s in r['source_ids']}
            return dict(relations=selected, sources=[s for s in self.sources if s['source_id'] in source_ids],
                reading_records=[r for reading in minimum_readings for r in reading['records']
                                 if r['source_id'] in source_ids], evidence_ids=self.evidence_ids)
        if self.batches is None and not self.saved_calls:
            known_cross_batches = self.partition(list(known_by_id), 'cross', known_cross_body)
            if not self.development and len(batches) * 2 + len(known_cross_batches) + 1 > MAX_EXTRA + 1:
                raise PartCapacityUnavailable('Complete review reading, coverage, joint checks and final decision '
                    'cannot fit the cumulative call allowance.')
            known_findings = prior_findings(self.sources)
            global_ids = set(global_source_ids(self.sources)) | {s for f in known_findings for s in f['source_ids']}
            minimum_final = dict(source_manifest=self.manifest,
                sources=[s for s in self.sources if s['source_id'] in global_ids], reading_records=minimum_readings,
                coverage_checks=[minimum_coverage(ids) for ids in batches],
                cross_checks=[minimum_cross(ids) for ids in known_cross_batches],
                required_relations=known_relations, previous_findings=known_findings,
                evidence_ids=self.evidence_ids)
            if not self.fits('final', 'final/' + digest(all_ids), minimum_final):
                raise PartCapacityUnavailable('Complete required review request exceeds its frozen input capacity.')
        readings, coverage, coverage_batches = [], [], []
        for ids in batches:
            reading = self.call('read', ids, read_body(ids),
                lambda p: validate_reading(p, ids, all_ids, self.evidence_ids))
            readings.append(reading)
            def coverage_body(selected):
                record = (dict(reading, records=[r for r in reading['records'] if r['source_id'] in selected])
                          if self.development else reading)
                return dict(read_body(selected), reading_record=record)
            selected_batches = ([b for b in self.coverage_batches if set(b) <= set(ids)]
                if self.coverage_batches is not None else
                self.partition(ids, 'coverage', coverage_body) if self.development else [ids])
            if [i for b in selected_batches for i in b] != ids:
                raise StateStoreError('Coverage batches changed or omitted their original reading sources.')
            for selected in selected_batches:
                check = self.call('coverage', selected, coverage_body(selected),
                    lambda p: validate_coverage(p, selected, all_ids))
                coverage.append(check); coverage_batches.append(selected)
                if check['omissions']:
                    raise PartCapacityUnavailable('Independent coverage found omitted scientific material; review remains blocked.')
        relations = explicit_relations(self.sources)
        for record in [*readings, *coverage]:
            for row in record['required_relations']:
                normalized = dict(source_ids=sorted(row['source_ids']), reason=row['reason'])
                relation = dict(relation_id=digest(normalized), **normalized)
                if relation not in relations:
                    relations.append(relation)
        relations.sort(key=lambda row: row['relation_id'])
        by_relation = {r['relation_id']: r for r in relations}
        def cross_body(ids):
            selected = [by_relation[i] for i in ids]
            ids = {s for r in selected for s in r['source_ids']}
            return dict(relations=selected, sources=[s for s in self.sources if s['source_id'] in ids],
                reading_records=[row for reading in readings for row in reading['records'] if row['source_id'] in ids],
                evidence_ids=self.evidence_ids)
        cross_batches = (self.cross_batches if self.cross_batches is not None
                         else self.partition(list(by_relation), 'cross', cross_body))
        if [i for batch in cross_batches for i in batch] != list(by_relation) or any(not b for b in cross_batches):
            raise StateStoreError('Review joint checks omit a required relationship.')
        if not self.development and len(self.attempts) + len(cross_batches) + 1 > MAX_EXTRA + 1:
            raise PartCapacityUnavailable('Required cross-source checks exceed the remaining review call allowance.')
        checks = []
        for ids in cross_batches:
            body = cross_body(ids)
            checks.append(self.call('cross', ids, body, lambda p: validate_cross(p,
                body['relations'], [s['source_id'] for s in body['sources']], self.evidence_ids)))
        globals_ = global_source_ids(self.sources)
        # Original sources of all findings remain available for adjudication;
        # the remaining sources have fully checked reading records in the file.
        findings = sourced_findings(readings, checks, sources=self.sources)
        final_ids = set(globals_) | {s for f in findings for s in f['source_ids']}
        final_body = dict(source_manifest=self.manifest, sources=[s for s in self.sources if s['source_id'] in final_ids],
            reading_records=readings, coverage_checks=coverage, cross_checks=checks,
            required_relations=relations, previous_findings=findings, evidence_ids=self.evidence_ids)
        rereads = []
        while True:
            def validate_decision(payload):
                if isinstance(payload, dict) and 'reread_request' in payload:
                    validate_reread(payload, all_ids, final_ids)
                else:
                    validate_final(payload, self.sources, readings, checks, self.evidence_ids, original_ids=final_ids)
            final = self.call('final', all_ids, final_body, validate_decision)
            if 'reread_request' not in final:
                break
            rereads.append(deepcopy(final))
            final_ids.update(final['reread_request']['source_ids'])
            final_body['sources'] = [s for s in self.sources if s['source_id'] in final_ids]
            final_body['reread_requests'] = deepcopy(rereads)
        dossier = dict(schema_version='edara.proposal-review-dossier/v3' if self.full_first else 'edara.proposal-review-dossier/v2' if self.development else DOSSIER_SCHEMA,
            implementation=self.implementation, root_sha256=self.root,
            **({'input_mode':'batched', 'selection_reason':'complete_final_request_exceeds_capacity'} if self.full_first else {}),
            **({'work_policy': deepcopy(self.work_policy), 'coverage_batches':coverage_batches} if self.development else {}),
            frozen_inputs=self.inputs, sources=self.sources, global_source_ids=globals_, batches=batches,
            reading_records=readings, coverage_checks=coverage, required_relations=relations,
            cross_batches=cross_batches, cross_checks=checks, attempts=self.attempts,
            extra_calls=len(self.attempts) - 1, reread_requests=rereads, final_response=final,
            final_receipt_sha256=digest(self.receipts[-1]))
        validate_dossier(dossier)
        return BatchedReviewResult(final['issues'], tuple(self.receipts), tuple(self.usages), dossier)


def validate_dossier(value):
    if isinstance(value, dict) and value.get('schema_version') in {'edara.proposal-review-dossier/v6','edara.proposal-review-dossier/v7','edara.proposal-review-dossier/v8','edara.proposal-review-dossier/v9','edara.proposal-review-dossier/v10','edara.proposal-review-dossier/v11','edara.proposal-review-dossier/v12','edara.proposal-review-dossier/v13'}:
        from .proposal_review_staged import validate_dossier as validate_staged
        return validate_staged(value)
    if isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-review-dossier/v4':
        from .proposal_review_readable import validate_dossier as readable
        return readable(value)
    full = isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-review-dossier/v3'
    if full and value.get('input_mode') == 'full':
        from .proposal_review_full import validate_direct
        return validate_direct(value)
    development = full or isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-review-dossier/v2'
    implementation = 'proposal-review/v5' if full else 'proposal-review/v4' if development else IMPLEMENTATION
    fields = {'schema_version', 'implementation', 'root_sha256', 'frozen_inputs', 'sources',
        'global_source_ids', 'batches', 'reading_records', 'coverage_checks', 'required_relations',
        'cross_batches', 'cross_checks', 'attempts', 'extra_calls', 'reread_requests', 'final_response', 'final_receipt_sha256'}
    try:
        if full:
            fields.update({'input_mode','selection_reason'})
            if value['input_mode'] != 'batched' or value['selection_reason'] != 'complete_final_request_exceeds_capacity':
                raise ModelOutputError('Whole review input selection differs.')
        if development:
            from .research_work_policy import validate, validate_progress, admit
            fields.update({'work_policy', 'coverage_batches'})
            validate(value['work_policy'])
        _exact(value, fields, 'Batched review dossier fields differ.')
        if (value['schema_version'] != ('edara.proposal-review-dossier/v3' if full else 'edara.proposal-review-dossier/v2' if development else DOSSIER_SCHEMA) or value['implementation'] != implementation
                or value['sources'] != build_materials(value['frozen_inputs'], whole_fields=development)
                or value['root_sha256'] != digest(dict(implementation=implementation, frozen_inputs=value['frozen_inputs']))
                or value['global_source_ids'] != global_source_ids(value['sources'])):
            raise ModelOutputError('Batched review dossier changed its original sources or definitions.')
        ids = [s['source_id'] for s in value['sources']]
        batches, readings, coverage = value['batches'], value['reading_records'], value['coverage_checks']
        coverage_batches = value['coverage_batches'] if development else batches
        if ([s for b in batches for s in b] != ids or any(not b for b in batches)
                or len(batches) != len(readings) or len(coverage_batches) != len(coverage)
                or [s for b in coverage_batches for s in b] != ids or any(not b for b in coverage_batches)
                or any(not any(set(c) <= set(b) for b in batches) for c in coverage_batches)):
            raise ModelOutputError('Batched review dossier has unread material.')
        evidence_ids = [r['evidence_id'] for r in value['frozen_inputs']['evidence_view'].get('evidence', [])]
        expected_relations = explicit_relations(value['sources'])
        for batch, reading in zip(batches, readings):
            validate_reading(reading, batch, ids, evidence_ids)
        for batch, check in zip(coverage_batches, coverage):
            validate_coverage(check, batch, ids)
            if check['omissions']:
                raise ModelOutputError('Batched review dossier contains unresolved coverage omissions.')
        for record in [*readings, *coverage]:
            for row in record['required_relations']:
                normalized = dict(source_ids=sorted(row['source_ids']), reason=row['reason'])
                relation = dict(relation_id=digest(normalized), **normalized)
                if relation not in expected_relations:
                    expected_relations.append(relation)
        expected_relations.sort(key=lambda r: r['relation_id'])
        if value['required_relations'] != expected_relations:
            raise ModelOutputError('Batched review dossier omits explicit or requested joint checks.')
        by_relation = {r['relation_id']: r for r in expected_relations}
        if ([r for b in value['cross_batches'] for r in b] != list(by_relation)
                or len(value['cross_batches']) != len(value['cross_checks']) or any(not b for b in value['cross_batches'])):
            raise ModelOutputError('Batched review dossier has unfinished joint checks.')
        for batch, check in zip(value['cross_batches'], value['cross_checks']):
            relations = [by_relation[i] for i in batch]
            validate_cross(check, relations, {s for r in relations for s in r['source_ids']}, evidence_ids)
        available = set(value['global_source_ids']) | {s for f in sourced_findings(readings, value['cross_checks'],
            sources=value['sources']) for s in f['source_ids']}
        if not isinstance(value['reread_requests'], list):
            raise ModelOutputError('Original-text reread history must be a list.')
        for payload in value['reread_requests']:
            validate_reread(payload, ids, available)
            available.update(payload['reread_request']['source_ids'])
        validate_final(value['final_response'], value['sources'], readings, value['cross_checks'], evidence_ids,
            original_ids=available)
        counts = Counter()
        attempts = value['attempts']
        if (not isinstance(attempts, list) or not attempts or (not development and len(attempts) > MAX_EXTRA + 1)
                or type(value['extra_calls']) is not int or value['extra_calls'] != len(attempts) - 1):
            raise ModelOutputError('Batched review exceeds its cumulative call allowance.')
        completed, rereads = [], []
        for ordinal, row in enumerate(attempts):
            row_fields = {'ordinal', 'node_id', 'kind', 'attempt', 'call_id', 'prompt_sha256',
                'receipt_sha256', 'status', 'error', 'payload_sha256'}
            if development:
                row_fields.add('work_progress')
                validate_progress(row['work_progress'])
                admit(row['work_progress'], attempts[:ordinal])
            _exact(row, row_fields, 'Batched review attempt fields differ.')
            counts[row['node_id']] += 1
            if (row['ordinal'] != ordinal or row['attempt'] != counts[row['node_id']]
                    or row['attempt'] < 1 or (not development and row['attempt'] > MAX_ATTEMPTS)
                    or row['kind'] not in {'read', 'coverage', 'cross', 'final'}
                    or row['status'] not in {'completed', 'invalid', 'truncated', 'reread_requested'}
                    or not row['node_id'].startswith(row['kind'] + '/')):
                raise ModelOutputError('Batched review refreshes a work unit or changes call ordering.')
            for key in ('prompt_sha256', 'receipt_sha256'):
                if not isinstance(row[key], str) or re.fullmatch('[a-f0-9]{64}', row[key]) is None:
                    raise ModelOutputError('Batched review provenance hash is invalid.')
            if row['status'] == 'completed':
                completed.append((row['node_id'], row['payload_sha256']))
            elif row['status'] == 'reread_requested':
                if row['node_id'] != 'final/' + digest(ids):
                    raise ModelOutputError('Original-text rereading changed its final adjudication owner.')
                rereads.append(row['payload_sha256'])
        expected = []
        for batch, reading in zip(batches, readings):
            expected.append(('read/' + digest(batch), digest(reading)))
            expected.extend(('coverage/' + digest(selected), digest(check))
                for selected, check in zip(coverage_batches, coverage) if set(selected) <= set(batch))
        expected.extend(('cross/' + digest(b), digest(p)) for b, p in zip(value['cross_batches'], value['cross_checks']))
        expected.append(('final/' + digest(ids), digest(value['final_response'])))
        if (completed != expected or rereads != [digest(p) for p in value['reread_requests']]
                or len({r['call_id'] for r in attempts}) != len(attempts)
                or attempts[-1]['receipt_sha256'] != value['final_receipt_sha256']):
            raise ModelOutputError('Batched review does not bind every phase and the actual final response.')
    except (KeyError, TypeError, ValueError, ModelOutputError) as exc:
        raise ArtifactValidationError(str(exc)) from exc
    return deepcopy(value)


def review_design(port, inputs):
    from .review_handoff import current
    model = port.model
    from .review_cycle import current as cycle_authority, ensure_prospective, DIALOGUE_SCHEMA
    authority=None
    if hasattr(model, 'transport'):
        view=model.transport.journal.store.view()
        if not current(view,model._operation_prefix):
            ensure_prospective(model)
        view=model.transport.journal.store.view();authority=cycle_authority(view)
        if authority is not None and authority['schema_version']==DIALOGUE_SCHEMA:
            from .scientific_dialogue import final_review_context
            if final_review_context(view,model._operation_prefix) is None:
                authority=None  # Historical invocations keep their original contract.
    if authority and not current(model.transport.journal.store.view(), model._operation_prefix):
        from .proposal_review_staged import run
        return run(port, freeze_inputs(port, inputs))
    if getattr(port, 'review_version', None) == 'v6':
        raise StateStoreError('Rubrics Review requires its prospective funded native round.')
    if hasattr(model, 'transport') and current(model.transport.journal.store.view(), model._operation_prefix):
        from .proposal_review_readable import run
        return run(port, freeze_inputs(port, inputs))
    return ReviewRunner(port, freeze_inputs(port, inputs)).run()


class SavedReviewModel:
    """Read saved deliveries while reconstructing the exact scientific requests."""
    def __init__(self, view, invocation, batch):
        from .model_recovery import active_calls
        from .research_contracts import RESEARCH_MODEL_CALL_SCHEMA_V2
        from .store_v2 import ObjectRef
        self.view, self.invocation = view, invocation
        self.rows = {}
        self.call_ids, self.receipts, self.usages = [], [], []
        self.last_receipt = self.last_usage = None
        self.index = 0
        prefix = invocation['invocation_id'] + ':model:scientific_reviewer:'
        for key, call in active_calls(view):
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            operation = request['operation_id']
            if operation.startswith(prefix):
                suffix = operation[len(prefix):]
                if not suffix.isdigit() or int(suffix) in self.rows:
                    raise StateStoreError('Batched review journal changed its stable call ordinals.')
                self.rows[int(suffix)] = (key, call, request)
        if set(self.rows) != set(range(len(self.rows))):
            raise StateStoreError('Batched review journal has missing calls.')
        self.saved_receipts = [view.read_object(ref) for ref in batch.audit_refs
            if ref.kind == 'research_artifact' and ref.object_schema == RESEARCH_MODEL_CALL_SCHEMA_V2]

    def dependency_review_history(self):
        from .proposal_dependency_history import history
        return history(self.view, self.invocation)

    def output_capacity(self):
        from .model_capacity import role_capacity
        return role_capacity(self.view, 'scientific_reviewer')

    def research_work_policy(self):
        from .research_work_policy import effective
        return effective(self.view, self.invocation)

    def context_fits(self, **messages):
        # Replay uses the recorded partition, whose complete coverage is checked
        # independently. Every actual capsule has its own budget/source validator;
        # re-running retrieval or the tokenizer is not needed to replay the judge.
        return True

    def preparation_resources(self):
        from .preparation_materials import resource_view
        return resource_view(self.view, self.invocation)

    def scientific_materials(self):
        from .scientific_materials import material_view
        return material_view(self.view,self.invocation)

    def proposal_rubrics_materials(self):
        from .proposal_rubrics_native import review_binding
        return review_binding(self.view, self.invocation)

    def preparation_materials(self):
        from .preparation_materials import material_view
        return material_view(self.view, self.invocation, 'scientific_reviewer')

    def research_goal(self):
        from .design_context_coverage import goal_context
        return goal_context(self.view)

    def research_goal_sources(self):
        return [dict(source_ref=ref.as_dict(), value=self.view.read_object(ref))
                for _, ref in self.view.references('inputs')
                if ref.object_schema in {'edara.research-topic-input/v2', 'edara.research-topic-input/v3'}]

    def revision_feedback(self):
        from .result_action_intent import revision_feedback
        return revision_feedback(self.view, self.invocation)

    def direction_feedback(self):
        from .direction_feedback import history
        return history(self.view)

    def evidence_feedback(self):
        from .policy_evidence_need import feedback
        return feedback(self.view)

    def saved_review_inputs(self):
        return saved_full_inputs(self.view, self.invocation['invocation_id'])

    def saved_review_calls(self):
        return saved_review_calls(self.view, self.invocation['invocation_id'])

    def call_proposal_review(self, *, system, prompt, max_tokens):
        import hashlib
        from edara.llm.client import parse_json_response
        from .context_encoding import prompt_matches
        from .model_budget_state import read_model_authorization
        from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
        from .research_memory import ContextBudgetExceeded
        from .research_revision import revision_system
        from .store_v2 import ObjectRef
        if self.index not in self.rows:
            raise StateStoreError('Batched review asks for an unsaved scientific response.')
        key, call, request = self.rows[self.index]
        self.index += 1
        self.last_request_max_tokens = request['parameters']['max_tokens']
        captured = self.view.read_object(ObjectRef.parse(request['context_ref']))
        expected_system = revision_system(self.view, self.invocation['invocation_id'], system,
            role='scientific_reviewer')
        reviewer = read_model_authorization(self.view)['roles']['scientific_reviewer']['identity']
        from .resume_state import current
        retained = current(self.view) is not None
        if retained:
            from .output_context import scientific_prompt
            original = json.loads(scientific_prompt(self.view, request))
            proposed = json.loads(prompt)
            old_meta = original['inputs']['review_composition']
            new_meta = proposed['inputs']['review_composition']
            if (original['operation'] != proposed['operation'] or any(
                    old_meta[k] != new_meta[k] for k in ('root_sha256', 'node_id', 'purpose'))
                    or original['inputs'].get('sources') != proposed['inputs'].get('sources')):
                raise StateStoreError('Saved review belongs to different scientific material or work.')
        if (captured['role'] != 'scientific_reviewer'
                or not retained and (captured['messages'][0]['content'] != expected_system or not prompt_matches(captured, prompt))
                or request['model_identity'] != reviewer
                or call['phase'] not in {'received', 'committed'} or call['usage'] is None
                or not 0 < request['parameters']['max_tokens'] <= max_tokens
                or self.output_capacity() is None and max_tokens != MAX_OUTPUT):
            raise StateStoreError('Saved batched review differs from its original sources, role or output authorization.')
        response, _ = read_provider_delivery(self.view.read_blob(ObjectRef.parse(call['response_ref'])),
            model_id=request['model_identity']['model_id'], usage=call['usage'], view=self.view)
        content = provider_response_content(response, allow_incomplete=True)
        request_hash = research_request_sha256(request['model_identity'], request['messages'])
        response_hash = hashlib.sha256(content.encode()).hexdigest()
        matches = [r for r in self.saved_receipts
            if r['request_sha256'] == request_hash and r['response_sha256'] == response_hash]
        if len(matches) != 1:
            raise StateStoreError('Batched review lacks its unique actual provider receipt.')
        self.last_receipt = matches[0]
        connections = sum(self.view.read_object(r)['invocation_id'] == key
            for _, r in self.view.references('network_operations'))
        self.last_usage = dict(cost_microusd=self.last_receipt['cost_microusd'] or 0,
            executor_calls=1, model_calls=1, network_requests=connections or 1)
        self.call_ids.append(key)
        self.receipts.append(self.last_receipt)
        self.usages.append(dict(self.last_usage))
        if response['choices'][0].get('finish_reason') == 'length':
            raise ContextBudgetExceeded('Output requires compact regeneration.',
                management=dict(cause='output_truncated', call_id=key))
        if not content.strip():
            raise ModelOutputError('Provider returned empty content; saved response has no decision.')
        try:
            payload, _ = parse_json_response(content)
        except ValueError as exc:
            raise ModelOutputError('Research response content is not exact JSON.') from exc
        if not isinstance(payload, dict):
            raise ModelOutputError('Research response content must be a JSON object.')
        return payload, dict(self.last_receipt), dict(self.last_usage)


def bound_review_inputs(view, invocation, workspace):
    saved = saved_full_inputs(view, invocation['invocation_id'])
    if saved is not None:
        return saved
    from .proposal_review_state import design_review_feedback
    from .experiment_commitment import commitment_for_inputs
    from .execution_preflight import execution_preflight, frozen_subject_config
    from .effective_budget import budget_arguments
    refs = invocation['inputs']
    inputs = dict(candidate=workspace.read_json(refs['candidate_sha256']),
        method=workspace.read_json(refs['method_sha256']), experiment=workspace.read_json(refs['experiment_plan_sha256']),
        evidence_view=workspace.read_json(refs['evidence_view_sha256']))
    feedback = design_review_feedback(workspace, refs, cycle_view=view)
    if feedback is not None:
        inputs['research_feedback'] = feedback
    commitment = commitment_for_inputs(view, inputs['experiment'])
    if commitment is not None:
        inputs['experiment_commitment'] = commitment
    inputs['execution_preflight'] = execution_preflight(inputs['experiment'],
        subject_config=frozen_subject_config(view), experiment_commitment=commitment,
        **budget_arguments(view, inputs['experiment'], at_state_ref=invocation['source_state_ref']))
    return inputs


def validate_request_sources(view, prepared, prompt):
    """Check the original authority behind a development review's sent sources."""
    from .store_v2 import CommitBatch
    from .model_budget_state import read_model_authorization
    from .native_proposal_state import proposal_review_history
    from .proposal_model_ports import ProposalModelReviewer
    from .research_workspace_v2 import ResearchArtifactReadView
    from .exploration_design import frozen_resources
    invocation = prepared['invocation']
    model = SavedReviewModel(view, invocation, CommitBatch(()))
    rubric = prepared['skill_spec']['skill_version'] == 'v6'
    full = rubric or prepared['skill_spec']['skill_version'] == 'v5'
    reviewer = ProposalModelReviewer(model, read_model_authorization(view)['roles']['scientific_reviewer']['identity'],
        review_history=lambda: proposal_review_history(view, invocation['invocation_id']),
        resource_summary=frozen_resources(view),
        rubrics=effective_rubrics(view) if rubric else None,
        review_version='v6' if rubric else 'v5' if full else 'v4')
    frozen = freeze_inputs(reviewer, bound_review_inputs(view, invocation, ResearchArtifactReadView(view)))
    sources = build_materials(frozen, whole_fields=True)
    body = prompt.get('inputs', {})
    meta = body.get('review_composition', {})
    from .model_capacity import validate_request_capacity
    validate_request_capacity(view, 'scientific_reviewer', meta)
    kind = prompt.get('operation', '').removeprefix('proposal.review.')
    if (kind not in {'read','coverage','cross','final'} or meta.get('implementation') != ('proposal-review/v5' if full else 'proposal-review/v4')
            or meta.get('root_sha256') != digest(dict(implementation='proposal-review/v5' if full else 'proposal-review/v4',frozen_inputs=frozen))
            or meta.get('work_policy') != model.research_work_policy()):
        raise StateStoreError('Development review request changed its frozen scientific authority.')
    if full and body.get('input_mode') == 'full':
        if kind != 'final' or body.get('sources') != sources or body.get('previous_findings') != prior_findings(sources):
            raise StateStoreError('Direct review omitted original sources or historical findings.')
    table = {r['source_id']:r for r in sources}
    selected = body.get('sources')
    if (not isinstance(selected,list) or any(not isinstance(r,dict) or r != table.get(r.get('source_id')) for r in selected)
            or len({r['source_id'] for r in selected}) != len(selected)
            or kind != 'cross' and body.get('source_manifest') != source_manifest(sources)):
        raise StateStoreError('Development review request changed its complete source catalog or original values.')


def audit_review(view, batch, prepared, result):
    from .review_cycle import ROUNDS
    if view.get(ROUNDS, prepared['invocation']['invocation_id']) and result['status'] == 'completed':
        from .proposal_review_staged import audit
        return audit(view, batch, prepared, result)
    from .review_handoff import current
    if current(view, prepared['invocation']['invocation_id']) and result['status'] == 'completed':
        from .proposal_review_readable import audit
        return audit(view, batch, prepared, result)
    from .model_budget_state import read_model_authorization
    from .native_proposal_state import proposal_review_history
    from .proposal_model_ports import ProposalModelReviewer
    from .research_workspace_v2 import ResearchArtifactReadView
    from .exploration_design import frozen_resources
    invocation = prepared['invocation']
    if (invocation['capability_id'] != 'proposal.design.review'
            or prepared['skill_spec']['skill_version'] not in {'v3', 'v4', 'v5', 'v6'} or result['status'] != 'completed'):
        return None
    rubric = prepared['skill_spec']['skill_version'] == 'v6'
    full = rubric or prepared['skill_spec']['skill_version'] == 'v5'
    development = full or prepared['skill_spec']['skill_version'] == 'v4'
    refs = [r for r in batch.audit_refs if r.kind == 'research_artifact'
        and r.object_schema == ('edara.proposal-review-dossier/v3' if full else 'edara.proposal-review-dossier/v2' if development else DOSSIER_SCHEMA) and r.sha256 in result['output_artifact_sha256']]
    if len(refs) != 1:
        raise StateStoreError('Batched scientific review requires exactly one original dossier.')
    dossier = validate_dossier(view.read_object(refs[0]))
    workspace = ResearchArtifactReadView(view, staged_refs=tuple(r for r in batch.audit_refs if r.kind == 'research_artifact'))
    model = SavedReviewModel(view, invocation, batch)
    rubric = prepared['skill_spec']['skill_version'] == 'v6'
    full = rubric or prepared['skill_spec']['skill_version'] == 'v5'
    reviewer = ProposalModelReviewer(model, read_model_authorization(view)['roles']['scientific_reviewer']['identity'],
        review_history=lambda: proposal_review_history(view, invocation['invocation_id']),
        resource_summary=frozen_resources(view),
        rubrics=effective_rubrics(view) if rubric else None,
        review_version='v6' if rubric else 'v5' if full else 'v4' if development else 'v3')
    frozen = freeze_inputs(reviewer, bound_review_inputs(view, invocation, workspace))
    if frozen != dossier['frozen_inputs']:
        raise StateStoreError('Scientific dossier changed the full goal, source design, feedback or execution constraints.')
    rebuilt = ReviewRunner(reviewer, frozen, batches=dossier.get('batches'), cross_batches=dossier.get('cross_batches'),
        coverage_batches=dossier.get('coverage_batches')).run()
    if rebuilt.dossier != dossier or model.index != len(model.rows):
        raise StateStoreError('Scientific dossier or final judgment differs from the original independent responses.')
    artifacts = set(result['output_artifact_sha256'])
    if any(row['receipt_sha256'] not in artifacts for row in dossier['attempts']):
        raise StateStoreError('Scientific dossier omits a real provider receipt from its execution.')
    return rebuilt


def audit_recovery_calls(view, batch, prepared, result):
    rebuilt = audit_review(view, batch, prepared, result)
    if rebuilt is None:
        return set()
    categories = ({'final_missing', 'format_invalid', 'truncated'}
        if rebuilt.dossier['schema_version'] in {'edara.proposal-review-dossier/v6','edara.proposal-review-dossier/v7','edara.proposal-review-dossier/v8','edara.proposal-review-dossier/v9','edara.proposal-review-dossier/v10','edara.proposal-review-dossier/v11','edara.proposal-review-dossier/v12','edara.proposal-review-dossier/v13'}
        else {'invalid', 'truncated'})
    return {row['call_id'] for row in rebuilt.dossier['attempts'] if row['status'] in categories}
