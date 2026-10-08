"""Whole-design acceptance requires original reading, coverage and judgment."""
from copy import deepcopy
import json

import pytest
import proposal_fixture as f

from edara.agent.proposal_model_ports import ProposalModelReviewer
from edara.agent.proposal_review_v3 import (ReviewRunner, build_materials, validate_dossier,
    validate_final, sourced_findings, PartCapacityUnavailable, DOSSIER_SCHEMA)
from edara.agent.output_feedback import ModelOutputError
from edara.agent.research_memory import ContextBudgetExceeded
from edara.agent.skill_contracts import canonical_sha256 as digest
from edara.errors import ArtifactValidationError


FINDING = dict(rule_id='hypothesis_overclaim', evidence_ids=[],
    message='The claim includes the adverse condition but its counterevidence is unresolved.')


def response(request, *, findings=False, unresolved=False, omit=False, resolve=False):
    body = request['inputs']
    kind = request['operation'].rsplit('.', 1)[-1]
    ids = [s['source_id'] for s in body.get('sources', [])]
    if kind == 'read':
        return dict(records=[dict(source_id=s['source_id'], assessment='Original material assessed in full.',
            limitations=['Only valid within the supplied conditions.'], counterevidence=[], open_questions=[],
            findings=[deepcopy(FINDING)] if findings and '/counterevidence/' in s['path'] else [])
            for s in body['sources']], required_relations=[])
    if kind == 'coverage':
        return dict(checked_source_ids=ids,
            omissions=[dict(source_ids=ids[:1], message='A nonlocal limitation was omitted.')] if omit else [],
            required_relations=[])
    if kind == 'cross':
        return dict(checked_relation_ids=[r['relation_id'] for r in body['relations']], findings=[],
            unresolved_source_ids=ids[:1] if unresolved else [], assessment='All explicit shared definitions checked together.')
    assert kind == 'final'
    issues, dispositions = [], []
    for finding in body['previous_findings']:
        resolved = resolve or finding.get('original_finding', {}).get('status') == 'resolved'
        if not resolved:
            issue = (dict(rule_id='hypothesis_overclaim', evidence_ids=[], message=finding['finding']['message'])
                     if finding.get('legacy_finding') else deepcopy(finding['finding']))
            if issue not in issues:
                issues.append(issue)
        dispositions.append(dict(finding_id=finding['finding_id'], status='resolved' if resolved else 'retained',
            issue_indexes=[] if resolved else [issues.index(issue)], source_ids=finding['source_ids'],
            reason='The original boundary condition is preserved in the final interpretation.'))
    unknown = sorted({s for c in body['cross_checks'] for s in c['unresolved_source_ids']})
    if unknown and not issues:
        issues.append(deepcopy(FINDING))
    return dict(issues=issues, coverage=dict(checked_ids=[s['source_id'] for s in body['source_manifest']],
        unresolved_ids=unknown), finding_dispositions=dispositions)


class ReviewModel:
    def __init__(self, *, read_bytes=5000, fault=None, **behavior):
        self.read_bytes, self.fault, self.behavior = read_bytes, fault, behavior
        self.requests, self.call_ids = [], []
        self.receipts, self.usages = [], []
        self.last_receipt = self.last_usage = None

    def context_fits(self, *, system, prompt):
        request = json.loads(prompt)
        if request['operation'] == 'proposal.review.read':
            return len(json.dumps(request['inputs']['sources'])) <= self.read_bytes
        return True

    def call_proposal_review(self, *, system, prompt, max_tokens):
        assert max_tokens == 32768
        request = json.loads(prompt)
        self.requests.append(request)
        call_id = 'review-call-' + str(len(self.call_ids))
        self.call_ids.append(call_id)
        self.last_receipt = f._model_receipt(f.REVIEWER_IDENTITY, role='research_reviewer', label=call_id)
        self.last_usage = deepcopy(f.USAGE)
        self.receipts.append(self.last_receipt); self.usages.append(self.last_usage)
        result = response(request, **self.behavior)
        if self.fault:
            self.fault(request, result)
        return result, self.last_receipt, self.last_usage


def inputs():
    return dict(candidate={'claim':'Intervention preserves accuracy in both conditions.'},
        method={'definition':'Compare the complete bounded intervention.'},
        experiment={'metrics':['accuracy'], 'analysis_plan':{'metric':'accuracy', 'unit_of_analysis':'individual'},
            'procedures':[{'step_id':'first', 'metric':'accuracy', 'text':'Exact first procedure.'},
                          {'step_id':'second', 'depends_on':['first'], 'text':'Exact final procedure.'}]},
        evidence_view={'evidence':[{'evidence_id':'ev-positive', 'text':'Positive result only below threshold.'}],
            'counterevidence':[{'evidence_id':'ev-negative', 'text':'Negative result above threshold.'}]},
        research_goal=[{'item_id':'goal', 'kind':'objective', 'text':'Both conditions matter.'}],
        review_history=[{'issue_id':'old-objection', 'status':'resolved', 'message':'Never discard the adverse-condition objection.'}])


def setup(**kwargs):
    model = ReviewModel(**kwargs)
    port = ProposalModelReviewer(model, f.REVIEWER_IDENTITY, review_version='v3')
    return model, port


def test_catalog_preserves_nested_identity_objects_and_every_original_field():
    original = inputs()
    original['experiment']['plan_id'] = 'plan-large'
    original['evidence_view']['evidence_view_id'] = 'evidence-large'
    original['extra'] = {'unknown': ['Do not treat this as optional.', {}]}
    sources = build_materials(original)
    by_path = {s['path']: s for s in sources}
    assert by_path['/experiment/procedures/0']['value'] == original['experiment']['procedures'][0]
    assert by_path['/evidence_view/counterevidence/0']['value'] == original['evidence_view']['counterevidence'][0]
    assert by_path['/extra/unknown/1']['value'] == {}
    assert all(s['sha256'] == digest(s['value']) for s in sources)
    previous = by_path['/extra/unknown/0']['source_id']
    original['extra']['unknown'][0] += ' Preserve this nonlocal limitation.'
    assert next(s for s in build_materials(original) if s['path'] == '/extra/unknown/0')['source_id'] != previous


def test_batched_readings_never_approve_and_final_receipt_is_real():
    model, port = setup(read_bytes=1500)
    result = ReviewRunner(port, inputs()).run()
    dossier = result.dossier
    assert len(dossier['batches']) >= 2
    assert dossier['schema_version'] == DOSSIER_SCHEMA
    assert result.issues == []
    assert [r['operation'] for r in model.requests][-1] == 'proposal.review.final'
    assert all('issues' not in record for record in dossier['reading_records'])
    assert all(not check['omissions'] for check in dossier['coverage_checks'])
    assert dossier['final_receipt_sha256'] == digest(result.receipts[-1])
    assert dossier['extra_calls'] == len(result.receipts)-1 <= 12
    final = model.requests[-1]['inputs']
    assert any('/review_history/' in s['path'] for s in final['source_manifest'])
    assert any('/evidence_view/counterevidence/' in s['path'] for s in final['source_manifest'])
    assert final['cross_checks']
    validate_dossier(dossier)


def test_final_requires_actual_disposition_of_nonlocal_counterevidence():
    model, port = setup(findings=True)
    result = ReviewRunner(port, inputs()).run()
    assert result.issues == [FINDING]
    broken = deepcopy(result.dossier)
    broken['final_response']['issues'] = []
    with pytest.raises(ArtifactValidationError, match='disposition|blocking issue'):
        validate_dossier(broken)
    broken = deepcopy(result.dossier)
    broken['final_response']['finding_dispositions'] = []
    with pytest.raises(ArtifactValidationError, match='every previous'):
        validate_dossier(broken)
    _, resolved_port = setup(findings=True, resolve=True)
    resolved = ReviewRunner(resolved_port, inputs()).run()
    assert resolved.issues == []
    assert resolved.dossier['final_response']['finding_dispositions'][0]['status'] == 'resolved'


def test_coverage_omission_blocks_before_any_final_call():
    model, port = setup(omit=True)
    with pytest.raises(PartCapacityUnavailable, match='omitted scientific'):
        ReviewRunner(port, inputs()).run()
    assert [r['operation'] for r in model.requests] == ['proposal.review.read', 'proposal.review.coverage']


def test_cross_source_conflict_cannot_be_erased_by_final_empty_findings():
    _, port = setup(unresolved=True)
    result = ReviewRunner(port, inputs()).run()
    assert result.issues
    final = deepcopy(result.dossier['final_response'])
    final['issues'] = []
    with pytest.raises(ModelOutputError, match='cannot produce'):
        validate_final(final, result.dossier['sources'], result.dossier['reading_records'],
            result.dossier['cross_checks'], ['ev-positive'])
    final['coverage']['unresolved_ids'] = []
    with pytest.raises(ModelOutputError, match='hides'):
        validate_final(final, result.dossier['sources'], result.dossier['reading_records'],
            result.dossier['cross_checks'], ['ev-positive'])


def test_final_capacity_stop_does_not_call_the_final_judge(monkeypatch):
    model, port = setup()
    fits = model.context_fits
    monkeypatch.setattr(model, 'context_fits', lambda **kw:
        json.loads(kw['prompt'])['operation'] != 'proposal.review.final' and fits(**kw))
    with pytest.raises(PartCapacityUnavailable, match='frozen input capacity'):
        ReviewRunner(port, inputs()).run()
    assert not any(r['operation'] == 'proposal.review.final' for r in model.requests)


@pytest.mark.parametrize('truncated', [False, True])
def test_illegal_and_truncated_outputs_consume_three_stable_attempts(truncated):
    def fault(request, payload):
        if request['operation'] == 'proposal.review.read':
            if truncated:
                raise ContextBudgetExceeded('truncated', management={'cause':'output_truncated'})
            payload['records'] = []
    model, port = setup(fault=fault)
    with pytest.raises(PartCapacityUnavailable, match='three cumulative'):
        ReviewRunner(port, inputs()).run()
    assert len(model.call_ids) == 3
    compositions = [r['inputs']['review_composition'] for r in model.requests]
    assert len({r['node_id'] for r in compositions}) == 1
    assert [r['attempt'] for r in compositions] == [1, 2, 3]


def test_repair_retries_preserve_every_attempt_and_total_allowance():
    def fault(request, payload):
        if request['inputs']['review_composition']['attempt'] == 1:
            payload['forbidden_approval'] = True
    model, port = setup(fault=fault)
    result = ReviewRunner(port, inputs()).run()
    assert any(a['status'] == 'invalid' for a in result.dossier['attempts'])
    assert len(result.receipts) == len(model.call_ids)
    assert result.dossier['extra_calls'] == len(model.call_ids)-1
    validate_dossier(result.dossier)
    _, many = setup(read_bytes=1000, fault=fault)
    with pytest.raises(PartCapacityUnavailable, match='twelve additional|remaining review call allowance'):
        ReviewRunner(many, inputs()).run()
    assert len(many.model.call_ids) <= 13


def test_missing_catalog_or_joint_check_fails_closed():
    _, port = setup()
    result = ReviewRunner(port, inputs()).run()
    broken = deepcopy(result.dossier)
    broken['sources'].pop()
    with pytest.raises(ArtifactValidationError, match='original sources'):
        validate_dossier(broken)
    broken = deepcopy(result.dossier)
    broken['required_relations'] = []
    with pytest.raises(ArtifactValidationError, match='omits explicit'):
        validate_dossier(broken)


def test_unshardable_complete_object_and_too_many_batches_stop_before_paid_calls():
    model, port = setup(read_bytes=100)
    with pytest.raises(PartCapacityUnavailable, match='complete required'):
        ReviewRunner(port, inputs()).run()
    assert not model.call_ids
    model, port = setup(read_bytes=600)
    with pytest.raises(PartCapacityUnavailable, match='cumulative call allowance'):
        ReviewRunner(port, inputs()).run()
    assert not model.call_ids


def test_final_requests_exact_original_text_with_the_same_attempt_owner():
    def fault(request, payload):
        body = request['inputs']
        if request['operation'] == 'proposal.review.final' and body['review_composition']['attempt'] == 1:
            available = {s['source_id'] for s in body['sources']}
            wanted = next(s['source_id'] for s in body['source_manifest'] if s['source_id'] not in available)
            payload.clear()
            payload['reread_request'] = dict(source_ids=[wanted], reason='Need the exact nonlocal boundary condition.')
    model, port = setup(fault=fault)
    result = ReviewRunner(port, inputs()).run()
    finals = [r for r in model.requests if r['operation'] == 'proposal.review.final']
    assert len(finals) == 2
    assert [r['inputs']['review_composition']['attempt'] for r in finals] == [1, 2]
    assert len({r['inputs']['review_composition']['counter_owner'] for r in finals}) == 1
    request = result.dossier['reread_requests'][0]['reread_request']
    assert set(request['source_ids']) <= {s['source_id'] for s in finals[-1]['inputs']['sources']}
    assert result.dossier['attempts'][-2]['status'] == 'reread_requested'
    validate_dossier(result.dossier)


@pytest.mark.parametrize('topic', ['clinical diagnostic calibration', 'robot control stability', 'multi-agent judgments'])
def test_scientific_topic_does_not_change_complete_source_coverage(topic):
    _, port = setup()
    material = inputs()
    material['candidate']['claim'] = topic
    material['unknown_scientific_constraint'] = 'A constraint outside the named experiment fields.'
    result = ReviewRunner(port, material).run()
    assert '/unknown_scientific_constraint' in {s['path'] for s in result.dossier['sources']}
    assert sorted(result.dossier['final_response']['coverage']['checked_ids']) == sorted(
        s['source_id'] for s in result.dossier['sources'])


@pytest.mark.parametrize('feedback_field', ['review_history', 'research_feedback', 'revision_feedback',
                                          'direction_feedback', 'evidence_feedback'])
def test_prior_structured_objection_survives_empty_reading_and_coverage_findings(feedback_field):
    original = inputs()
    history = original.pop('review_history')
    history[0]['status'] = 'open'
    original[feedback_field] = history if feedback_field == 'review_history' else {'issues': history}
    model, port = setup()
    result = ReviewRunner(port, original).run()
    assert all(not row['findings'] for read in result.dossier['reading_records'] for row in read['records'])
    assert not any(check['omissions'] for check in result.dossier['coverage_checks'])
    assert result.issues[0]['message'] == history[0]['message']
    def remove_previous(request, payload):
        if request['operation'] == 'proposal.review.final':
            payload['issues'] = []
            payload['finding_dispositions'] = []
    model, port = setup(fault=remove_previous)
    with pytest.raises(PartCapacityUnavailable, match='three cumulative'):
        ReviewRunner(port, original).run()
    assert len([r for r in model.requests if r['operation'] == 'proposal.review.final']) == 3


def test_minimum_coverage_request_is_admitted_before_reading(monkeypatch):
    model, port = setup()
    fits = model.context_fits
    monkeypatch.setattr(model, 'context_fits', lambda **kw:
        json.loads(kw['prompt'])['operation'] != 'proposal.review.coverage' and fits(**kw))
    with pytest.raises(PartCapacityUnavailable, match='complete required'):
        ReviewRunner(port, inputs()).run()
    assert model.call_ids == []


def test_coverage_minimum_drives_smaller_read_batches_instead_of_false_block(monkeypatch):
    model, port = setup(read_bytes=5000)
    fits = model.context_fits
    def shared_fit(**kw):
        request = json.loads(kw['prompt'])
        if request['operation'] == 'proposal.review.coverage':
            return len(json.dumps(request['inputs']['sources'])) <= 1600
        return fits(**kw)
    monkeypatch.setattr(model, 'context_fits', shared_fit)
    result = ReviewRunner(port, inputs()).run()
    assert len(result.dossier['batches']) > 1
    assert result.dossier['final_response']['coverage']['unresolved_ids'] == []


def test_minimum_complete_dossier_is_checked_before_any_paid_read(monkeypatch):
    model, port = setup()
    fits = model.context_fits
    def shared_fit(**kw):
        request = json.loads(kw['prompt'])
        if request['operation'] == 'proposal.review.final':
            return not request['inputs']['reading_records']
        return fits(**kw)
    monkeypatch.setattr(model, 'context_fits', shared_fit)
    with pytest.raises(PartCapacityUnavailable, match='frozen input capacity'):
        ReviewRunner(port, inputs()).run()
    assert model.call_ids == []


def test_saved_cross_checks_replay_reader_discovered_relations_without_new_preflight(monkeypatch):
    def relation(request, payload):
        if request['operation'] == 'proposal.review.read':
            ids = [s['source_id'] for s in request['inputs']['sources']]
            if len(ids) >= 2:
                payload['required_relations'] = [dict(source_ids=ids[:2], reason='Reader discovered a joint limitation.')]
    model, port = setup(read_bytes=100000, fault=relation)
    original = ReviewRunner(port, inputs()).run()
    replay, replay_port = setup()
    monkeypatch.setattr(replay, 'saved_review_calls', lambda: deepcopy(model.requests), raising=False)
    monkeypatch.setattr(replay, 'context_fits', lambda **kw: pytest.fail('Saved work must not repeat initial preflight'))
    def read_saved(*, system, prompt, max_tokens):
        index = len(replay.call_ids)
        assert json.loads(prompt) == model.requests[index]
        payload = response(model.requests[index])
        relation(model.requests[index], payload)
        replay.call_ids.append(model.call_ids[index])
        replay.last_receipt, replay.last_usage = model.receipts[index], model.usages[index]
        return payload, replay.last_receipt, replay.last_usage
    monkeypatch.setattr(replay, 'call_proposal_review', read_saved)
    rebuilt = ReviewRunner(replay_port, inputs()).run()
    assert rebuilt.dossier == original.dossier
