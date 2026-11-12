from __future__ import annotations

from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.research import candidate_comparison as comparison
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_research_versions import research, idea_request, approve  # noqa: F401


def candidates(research):
    db, service, contract = research
    values = []
    for index in range(2):
        request = idea_request(contract, artifact=f"compare-{index}", key=f"compare-{index}")
        request = request.model_copy(update={"payload": {**request.payload, "mechanism": f"Measure the bridge at resolution {index + 1}.", "prediction": f"The outcome changes at resolution {index + 1}."}})
        value = service.create_version(request)
        values.append(service.get_version(value["version_id"]))
    return values


def _supported(packet, relation="distinct"):
    raw = comparison.fixture_unknown_output(packet)
    raw["confidence"] = "supported"
    for priority in raw["priority"]:
        card = next(item for item in packet["candidates"] if item["candidate_ref"] == priority["candidate_ref"])
        priority["evidence_refs"] = [card["evidence"][0]["evidence_id"]]
        priority["novelty_status"] = "duplicate" if relation == "duplicate" else "contrast_supported"
        priority["contribution_refs"] = [f"candidate:{priority['candidate_ref']}/payload/mechanism"]
    for pair in raw["pairings"]:
        pair["relation"] = relation
        for side in ("left", "right"):
            card = next(item for item in packet["candidates"] if item["candidate_ref"] == pair[side + "_ref"])
            pair[side + "_work_refs"] = [card["evidence"][0]["evidence_id"]]
    return raw


def _save(db, service, packet, raw):
    return comparison.create_or_reuse(
        db.conn, research=service, packet=packet, output=comparison.validate_output(packet, raw),
        reviewer={"reviewer_id": "comparison-fixture", "model_family": "independent-fixture", "config_hash": "fixture"},
        job_id="comparison-save", call_ids=(), cost_microusd=0,
    )


def _mandate(research):
    db, service, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract["version_id"], idea_portfolio={"protocol": comparison.PROTOCOL})
    return science, mandate


def test_comparison_unknown_is_valid_without_claiming_novelty(research):
    _, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    output = comparison.validate_output(packet, comparison.fixture_unknown_output(packet))
    assert output.confidence == "uncertain"
    assert all(pair.relation == "unknown" for pair in output.pairings)


def test_duplicate_needs_work_binding_for_each_side_and_same_related_work(research):
    _, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    raw = _supported(packet, relation="duplicate")
    assert comparison.validate_output(packet, raw).pairings[0].relation == "duplicate"
    bad = deepcopy(raw)
    bad["pairings"][0]["left_work_refs"] = []
    with pytest.raises(FrameworkError):
        comparison.validate_output(packet, bad)
    bad = deepcopy(packet)
    bad["candidates"][1]["evidence"][0]["paper_id"] = "unrelated-paper"
    with pytest.raises(FrameworkError, match="same cited related work"):
        comparison.validate_output(bad, raw)


def test_only_supported_all_duplicate_pair_enables_third_candidate(research):
    db, service, _ = research
    _, mandate = _mandate(research)
    values = candidates(research)
    before = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert before["comparison_ready"]
    assert not before["may_create_third_candidate"]
    packet = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()["artifacts"]))
    _save(db, service, packet, _supported(packet, relation="duplicate"))
    after = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert after["may_create_third_candidate"]
    assert len(after["duplicate_version_ids"]) == 2
    assert not after["eligible_version_ids"]


def test_comparison_receipt_preserves_priority_and_stales_on_idea_revision(research):
    db, service, contract = research
    _, mandate = _mandate(research)
    values = candidates(research)
    packet = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()["artifacts"]))
    raw = _supported(packet)
    raw["priority"].reverse()
    record = _save(db, service, packet, raw)
    status = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert status["comparison_id"] == record["comparison_id"]
    assert status["priority_version_ids"] == [packet["candidate_mapping"][item["candidate_ref"]] for item in raw["priority"]]
    assert not status["may_create_third_candidate"]
    old = values[0]
    service.create_version(idea_request(contract, artifact=old["artifact_id"], head=old["version_id"],
                                      key="changed-candidate", payload={**old["payload"], "prediction": "A changed prediction."}))
    updated = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert updated["comparison_id"] is None
    assert updated["comparison_ready"]
    historical = comparison.project_status(db.conn, service, mandate, [*service.snapshot()['artifacts'], *values])
    assert historical['candidate_version_ids'] == updated['candidate_version_ids']
    assert comparison.get(db.conn, record["comparison_id"])["result"] == raw


def test_unknown_comparison_does_not_make_scientific_candidate_eligible(research):
    db, service, _ = research
    _, mandate = _mandate(research)
    values = candidates(research)
    packet = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()["artifacts"]))
    _save(db, service, packet, comparison.fixture_unknown_output(packet))
    status = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert status["novelty_status"] == "unconfirmed"
    assert not status["eligible_version_ids"]
    approve(db, service, values[0], key="independent-idea-review")
    status = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert status["eligible_version_ids"] == [values[0]["version_id"]]


def test_pair_similarity_alone_does_not_exclude_both_candidates_or_open_third(research):
    db, service, _ = research
    _, mandate = _mandate(research)
    candidates(research)
    packet = comparison.build_packet(service, comparison._candidate_versions(service, service.snapshot()['artifacts']))
    raw = _supported(packet, relation='duplicate')
    for item in raw['priority']:
        item['novelty_status'] = 'unconfirmed'
    _save(db, service, packet, raw)
    status = comparison.project_status(db.conn, service, mandate, service.snapshot()['artifacts'])
    assert not status['may_create_third_candidate']
    assert not status['duplicate_version_ids']


def test_operator_and_title_cannot_supply_duplicate_contribution_binding(research):
    _, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    raw = _supported(packet, relation='duplicate')
    for field in ('operator', 'title'):
        raw['priority'][0]['contribution_refs'] = ['candidate:A/payload/' + field]
        with pytest.raises(FrameworkError, match='substantive'):
            comparison.validate_output(packet, raw)
    raw['priority'][0]['contribution_refs'] = ['candidate:A/payload/mechanism']
    raw['priority'][0]['evidence_refs'] = []
    with pytest.raises(FrameworkError, match='cited related work'):
        comparison.validate_output(packet, raw)


def test_comparison_packet_projects_only_allowed_questions_and_payload(research):
    _, service, _ = research
    values = candidates(research)
    values[0] = deepcopy(values[0])
    values[0]['payload']['rq_ids'] = ['rq-1', 'outside']
    values[0]['payload']['rq_coverage'] = {'rq-1': 'direct', 'outside': 'direct'}
    packet = comparison.build_packet(service, values)
    assert packet['candidates'][0]['payload']['rq_ids'] == ['rq-1']
    assert packet['candidates'][0]['payload']['rq_coverage'] == {'rq-1': 'direct'}
    assert all(q['rq_id'] in packet['topic']['scope_rq_ids'] for q in packet['topic']['questions'])


def test_comparison_receipt_rejects_packet_tampering_and_recomputes_hashes(research):
    from edara.framework.research.store import digest
    db, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    record = _save(db, service, packet, comparison.fixture_unknown_output(packet))
    assert record['receipt']['result_sha256'] == digest(record['result'])
    assert record['receipt']['binding_sha256'] == digest(record['binding'])
    assert comparison.recompute(db.conn, record['comparison_id'])['valid']
    assert comparison.validate_output(record['packet'], record['result'])
    tampered = deepcopy(packet)
    tampered['candidates'][0]['payload']['mechanism'] = 'Unbound rewritten contribution.'
    with pytest.raises(FrameworkError, match='unchanged current topic'):
        _save(db, service, tampered, comparison.fixture_unknown_output(tampered))


def test_format_correction_cannot_change_scientific_judgments_or_priority(research):
    _, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    original = comparison.fixture_unknown_output(packet)
    repaired = deepcopy(original)
    original['priority'][0].pop('rationale')
    comparison.validate_correction(packet, original, repaired)
    repaired['priority'].reverse()
    with pytest.raises(FrameworkError, match='changed comparison priority'):
        comparison.validate_correction(packet, original, repaired)
    stronger = _supported(packet)
    with pytest.raises(FrameworkError, match='comparison confidence'):
        comparison.validate_correction(packet, original, stronger)
    with pytest.raises(FrameworkError, match='stronger novelty'):
        comparison.validate_correction(packet, 'uninterpretable output', stronger)


def test_selected_idea_revision_requires_fresh_comparison_review_and_selection(research):
    from tests.framework.test_research_versions import promotion
    from edara.framework.policy.program_schedule import next_program_obligation
    db, service, contract = research
    _, mandate = _mandate(research)
    candidates(research)
    ordered = comparison._candidate_versions(service, service.snapshot()['artifacts'])
    packet = comparison.build_packet(service, ordered)
    _save(db, service, packet, comparison.fixture_unknown_output(packet))
    first = ordered[0]
    approve(db, service, first)
    service.promote(promotion(service, first))
    def status():
        return comparison.project_status(db.conn, service, mandate, service.snapshot()['artifacts'])
    assert status()['selected_candidate_valid']
    service.create_version(idea_request(contract, artifact=first['artifact_id'], head=first['version_id'],
        key='selected-revision', payload={**first['payload'], 'prediction': 'A genuinely changed prospective prediction.'}))
    current = status()
    assert service.current_selection()['version_id'] == first['version_id']  # History retained.
    assert not current['selected_candidate_valid']
    assert current['comparison_ready'] and current['selectable_version_id'] is None
    obligation = next_program_obligation({'idea_portfolio': current, 'research': service.snapshot()})
    assert obligation['action'] == 'compare_candidates'


@pytest.mark.parametrize('code,unknown_hold,can_continue', [
    ('provider_http_error', 0, True),
    ('model_retry_exhausted', 0, True),
    ('provider_http_error', 100, False),
    ('outcome_unknown', 100, False),
    ('budget_exceeded', 0, False),
])
def test_comparison_unavailability_keeps_unknown_billing_and_budget_controls(research, monkeypatch, code, unknown_hold, can_continue):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.execution.service import RuntimeService
    from edara.framework.execution.store import initialize
    db, _, _ = research
    initialize(db.conn)
    actions = ResearchActions(None, db)
    error = FrameworkError(code, 'Fixed comparison failure with explicit accounting state.')
    def fail(*args):
        raise error
    monkeypatch.setattr(actions, '_perform_comparison', fail)
    monkeypatch.setattr(RuntimeService, 'budget', lambda self: {'unknown_hold_microusd': unknown_hold})
    if can_continue:
        result = actions._compare_candidates({}, 'offline-comparison-job')
        assert result['comparison_status'] == 'unconfirmed'
        assert result['scientific_qualification'] == 'not_assessed'
        assert result['comparison_error']['code'] == code
    else:
        with pytest.raises(FrameworkError) as captured:
            actions._compare_candidates({}, 'offline-comparison-job')
        assert captured.value is error


@pytest.mark.parametrize('action', ['compare_candidates', 'review_portfolio'])
def test_comparison_optional_problem_refs_use_exact_catalog(action):
    from edara.framework.policy.action_contract import task_schema, validate_task, INPUT_CONTRACT
    catalog = {'p1':{'kind':'problem','id':'problem-allowed','label':'Current scoped issue'},
               'v1':{'kind':'version','artifact_kind':'idea','id':'idea-1'}}
    schema = task_schema(action, '', None, None, catalog, input_contract=INPUT_CONTRACT)
    assert schema['properties']['problem_refs']['items']['enum'] == ['p1']
    with pytest.raises(FrameworkError) as invalid:
        validate_task({'purpose':'Compare the current candidates', 'candidate_refs':['v1'], 'problem_refs':['p2']},
            action=action, operation='', kind=None, target=None, catalog=catalog,
            input_contract=INPUT_CONTRACT, frozen_schema=schema)
    assert invalid.value.diagnostics['correctable'] is True
    assert any('problem_refs' in f['field_path'] for f in invalid.value.diagnostics['failures'])
