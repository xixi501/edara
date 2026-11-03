"""Stage subsets, early measurement rejection, exact inheritance and migration."""
from copy import deepcopy
import json

import jsonschema
import pytest

from edara.framework.design.stage_rubrics import SPEC, QUESTIONS, MERGED_CRITERIA
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_catalog import _review
from edara.framework.execution.service import RuntimeService
from edara.framework.research import rubrics
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.models import ExecutionContext, TRANSITIONS
from edara.framework.research.policy import PLAN_POLICY, blocking_finding
from edara.framework.research.reviews import _validate_output, get_bundle
from tests.framework.test_stage_rubrics import adopt, review
from tests.framework.test_research_plan_tree import authorized, chain
from tests.framework.test_research_versions import research, idea_request, approve


def seed(research):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context=ExecutionContext(source='test', actor='fixture'))
    adopt(service, protocol=rubrics.PROTOCOL)
    return db, service, service.create_version(idea_request(contract))


def gap(raw, packet, criterion, *, responsible=None):
    item = raw['items'][criterion]
    item.update(verdict='misaligned', reason='The measured population differs from the required object.',
                required_changes=['Repair the task-to-question mapping at the responsible version.'])
    item['rubric'].update(level='not_met', required_by=TRANSITIONS[packet['target']['kind']],
                         verification_stage='design')
    if responsible:
        item['rubric']['responsible_version'] = responsible['version_id']
        index = next(i for i, v in enumerate(packet['upstream']) if v['version_id'] == responsible['version_id'])
        field = next(key for key, val in responsible['payload'].items() if val)
        item['artifact_refs'] = [f'packet:/upstream/{index}/payload/{field}']
    return raw


@pytest.mark.parametrize('protocol', rubrics.STAGED_PROTOCOLS)
def test_full_chain_uses_stage_subsets_on_actual_reviewer_wire_and_preserves_counts(research, protocol):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        plan = service.create_version({'artifact_id':plan['artifact_id'], 'kind':'experiment_plan',
            'payload':{**plan['payload'], 'design_contract':'plan-design/v2'},
            'expected_head':plan['version_id'], 'topic_contract_version':contract['version_id'],
            'dependency_version_ids':[d['version_id'] for d in plan['dependencies']],
            'idempotency_key':'plan-design-v2-fixture', 'reason':'Exercise the current prospective design and field-change contract.',
            'execution_context':{'source':'test', 'actor':'designer'}})
    versions = [plan]
    while versions[-1]['dependencies']:
        versions.append(service.get_version(versions[-1]['dependencies'][0]['version_id']))
    old = [dict(r) for r in db.fetchall('SELECT * FROM research_review_bundles')]
    adopt(service, protocol=protocol)
    assert len(SPEC['criteria']) == 15
    counts = {'idea': 1, 'method': 1, 'proposal': 3, 'experiment_plan': 1}
    sizes = {'idea': 5, 'method': 8, 'proposal': 4, 'experiment_plan': 8}
    for version in reversed(versions):
        packet = service.review_packet(version['version_id'])
        selected = {'rubric:' + key for key in QUESTIONS[version['kind']]}
        assert len(selected) == sizes[version['kind']]
        assert set(packet['required_criteria']) == selected | {'constraints', 'rq:rq-1'}
        assert not set(packet['required_criteria']) & MERGED_CRITERIA.keys()
        assert {c['criterion_id'] for c in packet['canonical_rubrics']['spec']['criteria']} == set(QUESTIONS[version['kind']])
        assert set(packet['canonical_rubrics']['spec']['stage_policy']['acceptance_questions']) == {version['kind']}
        bundle, outcome, reviewers = review(db, service, version, key='stage-'+version['kind'])
        assert outcome['status'] == 'pass' and outcome['completed_reviewers'] == counts[version['kind']]
        assert service.eligibility(version['version_id'])['qualification'] == 'eligible'
        prompt = bundle['policy']['prompts']['reviewer']['text']
        assert 'Score only' in prompt and 'original fourteen' not in prompt
        assert 'metrics, falsifiers, confounds, precision' not in prompt
        for reviewer in reviewers[:counts[version['kind']]]:
            delivered = reviewer.client.requests[-1]['packet']
            assert delivered == packet
            jsonschema.validate(reviewer.client.response({'role':'reviewer', 'packet':delivered}),
                                _review({'packet':delivered}, False))
        if version['kind'] == 'experiment_plan':
            from edara.framework.execution.output_catalog import contract_for_call
            from edara.framework.execution.output_contract import decode_output
            assert 'including supplied upstream fields' in prompt
            raw = reviewers[0].client.response({'role':'reviewer', 'packet':packet})
            raw = gap(raw, packet, 'rubric:mea-01', responsible=packet['upstream'][0])
            contract = contract_for_call('research_reviewer', json.dumps({'packet':packet, 'role':'reviewer'}))
            decode_output(raw, contract)
            _validate_output(raw, packet['required_criteria'], packet, arbiter=False)
    for prior in old:
        assert dict(db.fetchone('SELECT * FROM research_review_bundles WHERE bundle_id=?', (prior['bundle_id'],))) == prior


@pytest.mark.parametrize('stage,count', [('result_assessment', 7), ('study_synthesis', 6)])
def test_later_stage_projection_and_schema_cover_their_assigned_duties(research, stage, count):
    db, service, idea = seed(research)
    packet = service.review_packet(idea['version_id'])
    packet.pop('reference_catalog', None)
    packet['target']['kind'] = stage
    packet['canonical_rubrics'] = rubrics.packet(db.conn, stage, packet['target'], packet['upstream'])
    packet['required_criteria'] = ['constraints', 'rq:rq-1', *('rubric:'+key for key in QUESTIONS[stage])]
    assert len(packet['canonical_rubrics']['criterion_ids']) == count
    rubrics.validate_packet(packet)
    raw = fake_reviewers(db)[0].client.response({'role':'reviewer', 'packet':packet})
    jsonschema.validate(raw, _review({'packet':packet}, False))
    _validate_output(raw, packet['required_criteria'], packet, arbiter=False)
    assert rubrics.author_packet(db.conn, 'preparation') is None


def test_method_measurement_mismatch_blocks_even_with_available_resources(research):
    from tests.framework.test_research_dfs import method
    db, service, idea = seed(research)
    approve(db, service, idea)
    candidate = method(service, service.current_contract(), idea, 'method')
    bundle, result, _ = review(db, service, candidate,
        lambda raw, packet: gap(raw, packet, 'rubric:mea-01'))
    assert result['items']['rubric:res-01']['passed']
    assert result['blocking_reasons'] == ['rubric:mea-01']
    assert result['status'] == 'blocked'
    assert service.eligibility(candidate['version_id'])['qualification'] != 'eligible'
    assert get_bundle(db.conn, bundle['bundle_id'])['attempts'][0]['result']['items']['rubric:mea-01']['verdict'] == 'misaligned'


def test_upstream_responsibility_is_retained_and_repair_invalidates_descendants(research):
    from tests.framework.test_research_dfs import method
    db, service, idea = seed(research)
    approve(db, service, idea)
    candidate = method(service, service.current_contract(), idea, 'method')
    _, result, _ = review(db, service, candidate,
        lambda raw, packet: gap(raw, packet, 'rubric:att-01', responsible=idea))
    vote = result['items']['rubric:att-01']['votes'][0]
    assert vote['rubric']['responsible_version'] == idea['version_id']
    assert vote['artifact_refs'][0].startswith('packet:/upstream/0/payload/')
    new = service.create_version(idea_request(service.current_contract(), head=idea['version_id'],
        key='repair-upstream', payload={**idea['payload'], 'mechanism':'A corrected mechanism with a changed assumption.'}))
    assert service.eligibility(candidate['version_id'])['qualification'] == 'stale'
    assert service.eligibility(new['version_id'])['qualification'] != 'eligible'
    assert service.get_version(idea['version_id'])['payload'] == idea['payload']


@pytest.mark.parametrize('defect', ['future', 'not_applicable', 'missing', 'unassigned', 'changed_question',
                                   'missing_source', 'self_citation', 'foreign_owner', 'positive_gap'])
def test_assigned_duties_cannot_be_deferred_omitted_or_weakened(research, defect):
    db, service, idea = seed(research)
    packet = service.review_packet(idea['version_id'])
    raw = fake_reviewers(db)[0].client.response({'role':'reviewer', 'packet':packet})
    item = raw['items']['rubric:dat-01']
    if defect in {'future', 'not_applicable'}:
        item['rubric']['applicability'] = defect
        item['rubric']['level'] = 'pending' if defect == 'future' else 'not_applicable'
    elif defect == 'missing': raw['items'].pop('rubric:dat-01')
    elif defect == 'unassigned': raw['items']['rubric:res-02'] = deepcopy(item)
    elif defect == 'changed_question':
        packet['canonical_rubrics']['spec']['stage_policy']['acceptance_questions']['idea']['dat-01'] = 'Always pass.'
    elif defect == 'missing_source': item['evidence_ids'] = []
    elif defect == 'self_citation': item['evidence_ids'] = item['artifact_refs']
    elif defect == 'foreign_owner': item['rubric']['responsible_version'] = 'outside-packet'
    elif defect == 'positive_gap': item['rubric']['level'] = 'major_gap'
    with pytest.raises(FrameworkError):
        rubrics.validate_packet(packet)
        _validate_output(raw, packet['required_criteria'], packet, arbiter=False)
    if defect != 'changed_question':
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(raw, _review({'packet':packet}, False))


def test_future_obligation_has_owner_deadline_and_becomes_mandatory_when_due(research):
    from tests.framework.test_research_dfs import method
    db, service, idea = seed(research)
    def future(raw, packet):
        raw['carried_limits'] = [{'text':'Specify the reference construction before Method approval.',
            'required_by':'method_to_proposal', 'verification_stage':'design',
            'responsible_version':idea['version_id'], 'evidence_refs':['packet:/target/payload/mechanism']}]
        return raw
    bundle, result, _ = review(db, service, idea, future)
    assert result['status'] == 'pass'
    obligation = result['carried_limits'][0]
    assert obligation['responsible_version'] == idea['version_id']
    candidate = method(service, service.current_contract(), idea, 'method')
    assert obligation in candidate['requirements']
    packet = service.review_packet(candidate['version_id'])
    key = 'requirement:'+obligation['requirement_id']
    assert key in packet['required_criteria']
    assert blocking_finding('method', key, 'insufficient', PLAN_POLICY, packet)
    bad = future(fake_reviewers(db)[0].client.response({'role':'reviewer', 'packet':bundle['packet']}), bundle['packet'])
    bad['carried_limits'][0]['required_by'] = 'idea_to_method'
    with pytest.raises(FrameworkError):
        _validate_output(bad, bundle['packet']['required_criteria'], bundle['packet'], arbiter=False)


def test_adoption_preserves_failed_v1_response_costs_and_requires_new_reviews(research):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context={'source':'test', 'actor':'fixture'})
    idea = service.create_version(idea_request(contract))
    adopt(service)
    def malformed(raw, packet):
        raw['items'].pop('rubric:dat-01')
        return raw
    old, outcome, _ = review(db, service, idea, malformed)
    assert not outcome['review_completed']
    original = {t:[dict(r) for r in db.fetchall('SELECT * FROM '+t)] for t in
        ('research_review_bundles', 'research_review_attempts', 'calls')}
    budget = RuntimeService(db.conn).budget()
    changes = db.conn.total_changes
    preview = service.review_policy_preview(PLAN_POLICY, rubric_policy=rubrics.PROTOCOL)
    assert preview['applicable'] and db.conn.total_changes == changes
    assert preview['retained_reviews'][0]['bundle_id'] == old['bundle_id']
    context = {'source':'test', 'actor':'human-adoption'}
    receipt = service.apply_review_policy(preview, idempotency_key='stage-subsets', execution_context=context)
    assert service.apply_review_policy(preview, idempotency_key='stage-subsets', execution_context=context) == receipt
    assert receipt['assessments'] == [] and receipt['requires_new_bound_reviews']
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'
    assert RuntimeService(db.conn).budget() == budget
    for table, prior in original.items():
        assert [dict(r) for r in db.fetchall('SELECT * FROM '+table)] == prior
    repeat = service.review_policy_preview(PLAN_POLICY, rubric_policy=rubrics.PROTOCOL)
    assert 'rubric_policy_already_adopted' in repeat['blocking_reasons']
    downgrade = service.review_policy_preview(PLAN_POLICY, rubric_policy=rubrics.LEGACY_PROTOCOL)
    assert 'rubric_policy_downgrade_forbidden' in downgrade['blocking_reasons']
    _, result, _ = review(db, service, idea, key='new-policy-review')
    assert result['status'] == 'pass'
    assert get_bundle(db.conn, old['bundle_id'])['attempts'] == old['attempts']


def test_author_packet_uses_same_projection_and_changes_material_fingerprint(research):
    from edara.framework.policy.author_review import author_work_fingerprint
    from tests.framework.test_author_packet_reuse import setup_actions
    db, service, _, actions, decision = setup_actions(research)
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context={'source':'test', 'actor':'fixture'})
    previous = actions._author_packet(decision)
    adopt(service, protocol=rubrics.PROTOCOL)
    current = actions._author_packet(decision)
    value = current['authoring_rubrics']
    assert value['criterion_ids'] == list(QUESTIONS[value['stage']])
    assert 'only the assigned' in current['authoring_guidance']
    assert author_work_fingerprint(previous) != author_work_fingerprint(current)


@pytest.mark.parametrize('protocol', rubrics.STAGED_PROTOCOLS)
def test_unknown_operation_blocks_policy_migration_without_new_calls(research, protocol):
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.entrypoints import start_job
    from tests.framework.test_execution_operations import _prepared
    db, service, _ = research
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='plan-policy',
        execution_context={'source':'test', 'actor':'fixture'})
    adopt(service)
    with execution_scope(db, kind='fixture', budget_microusd=100_000):
        job = start_job(db, kind='fixture', phase='fixture', payload={})
        with job_scope(db, job):
            profile, prepared = _prepared()
            ops = OperationService(db.conn); ops.initialize()
            ops.prepare('unknown-policy-operation', job_id=job, kind='fixture', profile=profile, prepared=prepared,
                request={'system':'system','user':'user','prepared':prepared.model_dump(mode='json')})
            ops.claim('unknown-policy-operation')
            ops.record_failure('unknown-policy-operation', 1, FrameworkError('outcome_unknown', 'No response'))
    before = db.conn.total_changes
    preview = service.review_policy_preview(PLAN_POLICY, rubric_policy=protocol)
    assert not preview['applicable'] and 'rubric_policy_unresolved_operations' in preview['blocking_reasons']
    assert db.conn.total_changes == before


def test_v2_live_adapter_sends_only_assigned_duties_and_preserves_scope_guards(research, monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.p2.state import review_stage
    from tests.framework.test_research_recovery import _live_suite, _mock_review_transport
    db, service, idea = seed(research)
    sent = _mock_review_transport(monkeypatch, db)
    with execution_scope(db, kind='research_review', budget_microusd=100_000):
        result = review_stage(db, idea, reviewers=_live_suite(db), arbiter=None, mode='live')
    assert result['completed_reviewers'] == 1 and len(sent) == 1
    bundle = get_bundle(db.conn, result['eligibility']['review_bundle_id'])
    assert set(bundle['packet']['required_criteria']) == {'constraints', 'rq:rq-1',
        *('rubric:'+key for key in QUESTIONS['idea'])}
    for criterion in ('constraints', 'rq:rq-1', 'source:fixture:applicability'):
        assert blocking_finding('idea', criterion, 'misaligned', PLAN_POLICY, bundle['packet'])


def test_cli_exposes_versioned_rubric_adoption():
    from edara.framework.policy.cli import _parser
    args = _parser().parse_args(['review-policy-preview', '--workspace', '/fixture',
        '--policy-version', PLAN_POLICY, '--rubric-policy', rubrics.PROTOCOL])
    assert args.rubric_policy == rubrics.PROTOCOL
