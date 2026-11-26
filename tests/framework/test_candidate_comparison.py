from __future__ import annotations

from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research import candidate_comparison as comparison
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
    mandate = _ensure_mandate(db.conn, contract["version_id"], idea_portfolio={"protocol": comparison.PROTOCOL})
    return db.conn, mandate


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
def test_comparison_unavailability_keeps_unknown_billing_and_budget_controls(research, code, unknown_hold, can_continue):
    from edara.framework.execution.context import execution_scope, job_scope, require_job
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.service import RuntimeControlError, RuntimeService
    from edara.framework.execution.store import initialize
    from edara.framework.policy.entrypoints import start_job
    from tests.framework.test_execution_operations import _prepared

    db, service, _ = research
    initialize(db.conn)
    _, mandate = _mandate(research)
    values = candidates(research)
    budget_limit = 1 if code == 'budget_exceeded' else 100_000
    with execution_scope(db, kind='comparison-guard', budget_microusd=budget_limit) as ex:
        job_id = start_job(db, kind='candidate_comparison', phase='p2', payload={'execution_id': ex['execution_id']})
        ops = OperationService(db.conn)
        ops.initialize()
        if unknown_hold:
            profile, prepared = _prepared(user='unknown-compare')
            with job_scope(db, job_id):
                ops.prepare(
                    'op-compare-unknown',
                    job_id=job_id,
                    kind='candidate_comparison',
                    profile=profile,
                    prepared=prepared,
                    request={'system': 'system', 'user': 'unknown-compare', 'prepared': prepared.model_dump(mode='json')},
                )
                ops.claim('op-compare-unknown')
                ops.record_failure('op-compare-unknown', 1, FrameworkError(code, 'Unknown transport hold'))
        rt = RuntimeService(db.conn)
        budget = rt.budget()
        if unknown_hold:
            assert budget['unknown_hold_microusd'] > 0
            with pytest.raises(FrameworkError) as blocked:
                ops.claim('op-compare-unknown')
            assert blocked.value.code == 'outcome_unknown'
            assert not can_continue
        elif code == 'budget_exceeded':
            profile, prepared = _prepared(user='budget-compare')
            with job_scope(db, job_id):
                ops.prepare(
                    'op-compare-budget',
                    job_id=job_id,
                    kind='candidate_comparison',
                    profile=profile,
                    prepared=prepared,
                    request={'system': 'system', 'user': 'budget-compare', 'prepared': prepared.model_dump(mode='json')},
                )
            with pytest.raises(RuntimeControlError) as blocked:
                ops.claim('op-compare-budget')
            assert blocked.value.code == 'budget_exceeded'
            assert not can_continue
        else:
            assert can_continue
            assert budget['unknown_hold_microusd'] == 0
            packet = comparison.build_packet(service, values)
            _save(db, service, packet, comparison.fixture_unknown_output(packet))
            status = comparison.project_status(db.conn, service, mandate, service.snapshot()['artifacts'])
            assert status['novelty_status'] == 'unconfirmed'
            assert not status['eligible_version_ids']


@pytest.mark.parametrize('field', ['evidence_refs', 'contribution_refs'])
def test_comparison_optional_problem_refs_use_exact_catalog(research, field):
    _, service, _ = research
    packet = comparison.build_packet(service, candidates(research))
    schema = comparison.output_schema(packet)
    assert schema['$defs']['Priority']['properties']['candidate_ref']['enum'] == ['A', 'B']
    raw = _supported(packet)
    for item in raw['priority']:
        item['contrast_basis'] = {
            'covered_by_prior_work': 'Source covers the reference.',
            'new_prediction_or_test': 'Controlled test discriminates the reversal.',
            'research_value': 'Identifies boundary.',
            'boundary': 'Supplied literature only.',
        }
    if field == 'evidence_refs':
        raw['priority'][0]['evidence_refs'] = ['ev-invented-999']
    else:
        raw['priority'][0]['contribution_refs'] = ['candidate:Z/payload/mechanism']
    with pytest.raises(FrameworkError):
        comparison.validate_output(packet, raw)


def test_comparison_packet_exposes_admitted_corpus_evidence_and_allows_corpus_citations(research):
    from edara.framework.execution.store import transaction
    db, service, _ = research
    cands = candidates(research)
    with transaction(db.conn):
        db.conn.execute(
            "INSERT INTO papers(paper_id, title, source_path, raw_sha256, raw_path, mode, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, 'fake', 'processed', '2026-01-01T00:00:00Z')",
            ("paper-corpus-prior", "Prior Bridge Benchmark", "/tmp/prior.pdf", "a" * 64, "/tmp/prior.txt"),
        )
        db.conn.execute(
            "INSERT INTO sections(section_id, paper_id, ordinal, title, text, text_sha256, selected, atomized, created_at) "
            "VALUES(?, ?, 1, 'Results', 'Prior bridge result text', ?, 1, 1, '2026-01-01T00:00:00Z')",
            ("sec-corpus-prior", "paper-corpus-prior", "b" * 64),
        )
        db.conn.execute(
            "INSERT INTO evidence(evidence_id, paper_id, section_id, kind, claim, payload, quote, status, review_status, created_at) "
            "VALUES(?, ?, ?, 'atom', ?, ?, ?, 'admitted', 'accepted_with_limits', '2026-01-01T00:00:00Z')",
            ("ev-corpus-dup", "paper-corpus-prior", "sec-corpus-prior",
             "Exact prior bridge already measured resolution shifts.",
             '{"conditions":["benchmark-1"],"limitations":["small sample"]}',
             "Quoted prior bridge result."),
        )
        db.conn.execute(
            "INSERT INTO evidence(evidence_id, paper_id, section_id, kind, claim, payload, quote, status, review_status, created_at) "
            "VALUES(?, ?, ?, 'atom', ?, '{}', 'Rejected noise.', 'rejected', 'rejected', '2026-01-01T00:00:00Z')",
            ("ev-corpus-rejected", "paper-corpus-prior", "sec-corpus-prior", "Noise claim."),
        )
        db.conn.execute(
            "INSERT INTO papers(paper_id, title, source_path, raw_sha256, raw_path, mode, status, created_at) "
            "VALUES('paper-excluded', 'Excluded Paper', '/tmp/ex.pdf', ?, '/tmp/ex.txt', 'fake', 'processed', '2026-01-01T00:00:00Z')",
            ("c" * 64,),
        )
        db.conn.execute(
            "INSERT INTO sections(section_id, paper_id, ordinal, title, text, text_sha256, selected, atomized, created_at) "
            "VALUES('sec-excluded', 'paper-excluded', 1, 'Intro', 'Excluded', ?, 1, 1, '2026-01-01T00:00:00Z')",
            ("d" * 64,),
        )
        db.conn.execute(
            "INSERT INTO evidence(evidence_id, paper_id, section_id, kind, claim, payload, quote, status, review_status, created_at) "
            "VALUES('ev-excluded', 'paper-excluded', 'sec-excluded', 'atom', 'Should be excluded', '{}', 'Excluded.', 'admitted', 'accepted', '2026-01-01T00:00:00Z')"
        )
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS p2_excluded_papers ("
            "paper_id TEXT PRIMARY KEY, reason TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        db.conn.execute(
            "INSERT OR REPLACE INTO p2_excluded_papers(paper_id, reason, created_at) "
            "VALUES('paper-excluded', 'quarantined', '2026-01-01T00:00:00Z')"
        )

    packet = comparison.build_packet(service, cands)
    corpus_ids = {item["evidence_id"] for item in packet["corpus_evidence"]}
    cited_ids = {e["evidence_id"] for card in packet["candidates"] for e in card["evidence"]}
    assert "ev-corpus-dup" in corpus_ids
    assert "ev-corpus-rejected" not in corpus_ids
    assert "ev-excluded" not in corpus_ids
    assert not (corpus_ids & cited_ids)
    assert "corpus_evidence" in comparison.system(packet)

    schema = comparison.output_schema(packet)
    # Schema allows ev-corpus-dup in both priority.evidence_refs and pairings.*_work_refs
    raw = comparison.fixture_unknown_output(packet)
    raw["confidence"] = "supported"
    for item in raw["priority"]:
        item["novelty_status"] = "duplicate"
        item["evidence_refs"] = ["ev-corpus-dup"]
        item["contribution_refs"] = [f"candidate:{item['candidate_ref']}/payload/mechanism"]
    raw["pairings"][0].update(relation="duplicate", left_work_refs=["ev-corpus-dup"], right_work_refs=["ev-corpus-dup"],
                               reason="Both ideas repeat the uncited prior corpus benchmark.")
    import jsonschema
    jsonschema.validate(raw, schema)
    validated = comparison.validate_output(packet, raw)
    assert validated.pairings[0].left_work_refs == ("ev-corpus-dup",)
    comparison.validate_correction(packet, raw, deepcopy(raw))

    legacy_packet = deepcopy(packet)
    legacy_packet.pop("corpus_evidence")
    with pytest.raises(FrameworkError, match="outside that candidate's frozen packet"):
        comparison.validate_output(legacy_packet, raw)
