"""Supplemental review prose is retained without acquiring scientific authority."""
from copy import deepcopy

import pytest

from edara.framework.execution.output import preview_recovery
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.output_projection import recover_projection
from edara.framework.execution.context import job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from edara.framework.policy import topic_core as core
from edara.framework.policy.entrypoints import start_job, finish_job
from tests.framework.test_topic_core_gate import harness, research, assert_blocked


NOTE = 'This judgment remains limited to the measured conditions; transfer is unestablished.'


@pytest.mark.parametrize('verdict', ['sufficient', 'gap', 'needs_more', 'technical_wait'])
def test_captured_review_explanation_recovers_and_remains_visible(harness, monkeypatch, verdict):
    h = harness
    h.portfolio()
    packet = core.action_packet(h.db.conn, 'core_exploration', 'e1')
    scientific = h.response('core_exploration', packet, verdict=verdict)
    h.outputs.append({**scientific, 'verdict_reason': NOTE})
    job = start_job(h.db, kind='topic_core_exploration', phase='topic_core', payload={'fixture': 'extra review prose'})
    with job_scope(h.db, job):
        with monkeypatch.context() as old:
            old.setattr('edara.framework.execution.output._decode_proof',
                        lambda proof, contract, request=None: decode_output(proof['result'], contract))
            with pytest.raises(OutputIssue):
                h.client.complete_json(core.SYSTEMS['core_exploration'], canonical(packet),
                                       job_id=job, kind='topic_core_exploration')
        call = h.client.last_call_id
        tables = ('calls', 'execution_operations', 'execution_attempts', 'execution_raw_responses', 'execution_processing')
        before = {t: [dict(r) for r in h.db.fetchall('SELECT * FROM ' + t)] for t in tables}
        budget = RuntimeService(h.db.conn).budget()
        changes = h.db.conn.total_changes
        preview = preview_recovery(h.db.conn, call)
        assert h.db.conn.total_changes == changes and preview['status'] == 'ready'
        assert preview['allowed_actions'] == ['apply_local_recovery']
        notes = preview['metadata']['explanatory_annotations']
        assert notes[0]['value'] == NOTE and notes[0]['grants_authority'] is False
        pending = core.unpublished_output(h.db.conn, 'core_exploration', packet)
        assert pending['result'] == scientific and pending['model_calls_required'] == 0
        assert pending['local_recovery_required']
        # Exercise the production action consumer; no fixture applies recovery.
        from edara.framework.policy.actions import ResearchActions
        from edara.framework.policy.dispatch import Dispatcher
        result = ResearchActions(Dispatcher(h.db.path.parent), h.db)._organize_evidence(
            {'parameters': {'core_operation': 'core_exploration', 'round_id': packet['round_id'],
                            'core_target': 'e1'}}, job)
        finish_job(h.db, job, result=result)
    assert result['status'] == verdict
    assert RuntimeService(h.db.conn).budget() == budget
    for t, original in before.items():
        after = [dict(r) for r in h.db.fetchall('SELECT * FROM ' + t)]
        assert all(r in after for r in original)
        if t != 'execution_processing':
            assert after == original
    view = core.projection(h.db.conn)
    member = next(m for m in view['members'] if m['atom_id'] == 'e1')
    assert member['state'] == verdict
    assert member['assessment']['explanatory_annotations'] == notes
    assert member['assessment']['explanation_operation_id'] == call
    assert view['counts']['reviewed'] == int(verdict in {'sufficient', 'gap'})
    assert_blocked(h)
    if verdict in {'sufficient', 'gap'}:
        for atom in ('e2', 'e3'):
            h.publish('core_exploration', atom)
        context = core.author_context(h.db.conn)
        bound = core.author_context(h.db.conn, {'provenance': core.version_binding(h.db.conn)})
        for value in (context, bound):
            actual = next(m for m in value['members'] if m['atom_id'] == 'e1')
            assert actual['assessment']['explanatory_annotations'] == notes


def contract():
    return OutputContract(role='topic_core_exploration', semantic_validator='topic_core_exploration/v1', schema={'type': 'object', 'properties': {
        'atom_id': {'type': 'string'}, 'verdict': {'enum': ['sufficient', 'needs_more']},
        'reason': {'type': 'string', 'minLength': 1}}, 'required': ['atom_id', 'verdict', 'reason']})


@pytest.mark.parametrize('field,value', [('verdict_reason', NOTE), ('rationale', [NOTE]), ('reason_detail', NOTE)])
def test_named_narrative_positions_preserve_canonical_fields(field, value):
    raw = {'atom_id': 'atom-1', 'verdict': 'needs_more', 'reason': 'Further evidence is required.', field: value}
    before = deepcopy(raw)
    result = recover_projection(raw, contract(), {})
    assert result['payload'] == {k: v for k, v in raw.items() if k != field}
    assert result['metadata']['explanatory_annotations'][0]['value'] == value
    assert raw == before


@pytest.mark.parametrize('change', [
    {'required_changes': ['Replace the scientific decision']}, {'verdict_override': 'sufficient'},
    {'fact_refs': ['foreign-fact']}, {'verdict_reason': {'verdict': 'sufficient'}},
    {'reason': None}, {'verdict': 'accepted'}, {'atom_id': None},
])
def test_explanatory_projection_never_repairs_operative_or_missing_scientific_fields(change):
    raw = {'atom_id': 'atom-1', 'verdict': 'needs_more', 'reason': 'Further evidence is required.',
           'verdict_reason': NOTE, **change}
    assert recover_projection(raw, contract(), {}) is None


def test_unregistered_consumer_cannot_hide_explanation_in_metadata():
    raw = {'atom_id': 'atom-1', 'verdict': 'needs_more', 'reason': 'Further evidence is required.', 'verdict_reason': NOTE}
    assert recover_projection(raw, contract().model_copy(update={'role': 'research_reviewer'}), {}) is None
