"""Actual LiveModelClient with fixed HTTP bytes; no network or scientific votes."""
import json
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.correction import complete_validated
from edara.framework.execution.output_contract import OutputIssue, decode_output
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.entrypoints import start_job
from edara.framework.research import candidate_comparison as comparison
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_execution_operations import _raw
from tests.framework.test_candidate_comparison import candidates
from tests.framework.test_research_versions import research  # noqa: F401


@pytest.mark.parametrize('damage', ['none', 'missing', 'foreign_ref', 'json_shape'])
def test_real_live_comparison_contract_and_bounded_new_correction_attempt(research, monkeypatch, damage):
    db, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    model_packet = {k: v for k, v in packet.items() if k != 'candidate_mapping'}
    user = json.dumps(model_packet, sort_keys=True)
    output = comparison.fixture_unknown_output(packet)
    broken = deepcopy(output)
    if damage == 'missing':
        broken['priority'][0].pop('rationale')
    if damage == 'foreign_ref':
        broken['priority'][0]['evidence_refs'] = ['unbound-evidence']
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        content = json.dumps(broken if len(sent) == 1 else output)
        if damage == 'json_shape' and len(sent) == 1:
            content = 'This captured response is not JSON.'
        return _raw(prepared, content=content)

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = LiveModelClient(db, _profile(), budget_microusd=500_000, phase='policy_actions')
    with execution_scope(db, kind='comparison-contract', budget_microusd=500_000):
        job = start_job(db, kind='policy_compare_candidates', phase='policy_actions', payload={})
        with job_scope(db, job):
            prepared = client.prepare_json(comparison.SYSTEM, user, kind='research_candidate_comparator')
            assert prepared.quote.cost_bound_microusd > 0
            legacy = client.prepare_json('Independent portfolio review', json.dumps({
                'protocol': 'idea-portfolio-review/v1', 'candidates': [{'candidate_ref': 'A'}]}),
                kind='research_idea_portfolio_reviewer')
            assert legacy.quote.cost_bound_microusd > 0
            # Missing and foreign fields must fail the real schema, before any science consumer.
            if damage in {'missing', 'foreign_ref'}:
                from edara.framework.execution.output_catalog import contract_for_call
                with pytest.raises(OutputIssue):
                    decode_output(broken, contract_for_call('research_candidate_comparator', user))
            result = complete_validated(client, comparison.SYSTEM, user, job_id=job,
                kind='research_candidate_comparator', validator=lambda raw: comparison.validate_output(packet, raw))
            assert result.model_dump(mode='json') == output
            count = 1 if damage == 'none' else 2
            assert len(sent) == count
            # Re-entry consumes the exact saved original/correction, without another send.
            again = complete_validated(client, comparison.SYSTEM, user, job_id=job,
                kind='research_candidate_comparator', validator=lambda raw: comparison.validate_output(packet, raw))
            assert again == result
            assert len(sent) == count
            assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == count
            calls = comparison.recorded_calls(db.conn, job)
            assert len(calls) == count
            assert sum(row['cost_microusd'] for row in calls) == db.fetchone('SELECT SUM(cost_microusd) n FROM execution_attempts')['n']


def test_missing_output_contract_is_detected_before_http_or_ledger_attempt(research, monkeypatch):
    db, _, _ = research
    client = LiveModelClient(db, _profile(), budget_microusd=500_000)
    sent = []
    monkeypatch.setattr('edara.framework.providers.live.send_raw', lambda *args: sent.append(args))
    with pytest.raises(FrameworkError, match='explicit output contract'):
        client.prepare_json('system', '{}', kind='missing_comparison_contract')
    assert not sent
    assert db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n'] == 0


def test_transport_unknown_keeps_original_operation_without_correction_or_resend(research, monkeypatch):
    db, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    user = json.dumps({k: v for k, v in packet.items() if k != 'candidate_mapping'}, sort_keys=True)
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        raise FrameworkError('outcome_unknown', 'No captured response; provider outcome is unknown.')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = LiveModelClient(db, _profile(), budget_microusd=500_000)
    with execution_scope(db, kind='comparison-unknown', budget_microusd=500_000):
        job = start_job(db, kind='policy_compare_candidates', phase='policy_actions', payload={})
        with job_scope(db, job):
            for _ in range(2):
                with pytest.raises(FrameworkError):
                    complete_validated(client, comparison.SYSTEM, user, job_id=job, kind='research_candidate_comparator',
                        validator=lambda raw: comparison.validate_output(packet, raw))
            assert len(sent) == 1
            assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 1


def test_live_comparator_requires_a_different_author_model_family(research, monkeypatch):
    from edara.framework.policy.runtime import build_portfolio_reviewer
    db, _, _ = research
    author = _profile()
    config = {'idea_portfolio': {'protocol': comparison.PROTOCOL},
              'p2_model_config': 'author-profile', 'portfolio_review_model_config': 'comparison-profile'}
    profiles = {'author-profile': author, 'comparison-profile': author}
    monkeypatch.setattr('edara.framework.policy.runtime.load_profile', lambda path: profiles[path])
    with pytest.raises(FrameworkError) as error:
        build_portfolio_reviewer(db, config, mode='live', budget_microusd=500_000)
    assert error.value.code == 'idea_portfolio_reviewer_not_independent'
    profiles['comparison-profile'] = author.model_copy(update={'model_family': 'independent-family'})
    client, descriptor = build_portfolio_reviewer(db, config, mode='live', budget_microusd=500_000)
    assert client.profile.model_family != author.model_family
    assert descriptor['model_family'] == client.profile.model_family
    assert db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n'] == 0
