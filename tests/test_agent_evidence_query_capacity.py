import json

import pytest

from edara.agent import context_list_work as work
from edara.agent.research_context import evidence_query_capacity_diagnostic
from edara.agent.research_evidence_contracts import validate_evidence_need_bindings
from edara.agent.research_model_ports import evidence_query_messages
from edara.agent.research_context import request_token_upper_bound
from edara.agent.output_feedback import ModelOutputError


def _plan():
    atoms = [
        {'atom_id': 'atom-a', 'atom_role': 'core', 'condition': 'bounded'},
        {'atom_id': 'atom-b', 'atom_role': 'supporting', 'condition': 'bounded'},
        {'atom_id': 'atom-c', 'atom_role': 'context', 'condition': 'bounded'},
        {'atom_id': 'atom-d', 'atom_role': 'context', 'condition': 'bounded'},
    ]
    body = {
        'instructions': 'Return needs as exact JSON.',
        'focus_portfolio': {'core': ['atom-a'], 'supporting': ['atom-b'], 'context': ['atom-c', 'atom-d']},
        'atoms': atoms,
    }
    return {
        'capability_id': 'evidence.query.plan',
        'prompt': json.dumps(body),
        'operation_id': 'invocation:model:proposer:0',
        'state_ref': {'sequence': 1}, 'source_hashes': ['source'],
        'implementation': 'context-manager/v2', 'system': 'Return JSON.',
        'snapshot': None,
    }, atoms, body['focus_portfolio']


def _needs(atom_id):
    return [
        {'atom_id': atom_id, 'need': 'direct_validation', 'priority': 'high', 'search_hint': 'direct'},
        {'atom_id': atom_id, 'need': 'boundary_condition', 'priority': 'high', 'search_hint': 'boundary'},
    ]


def test_query_shards_are_stable_and_merge_only_after_full_coverage():
    plan, atoms, focus = _plan()
    assert work.split(plan, 0, 4) == ((0, 2), (2, 4))
    left = json.loads(work.messages(plan, 0, 2)['prompt'])
    right = json.loads(work.messages(plan, 2, 4)['prompt'])
    assert [row['atom_id'] for row in left['atoms']] == ['atom-a', 'atom-b']
    assert left['focus_portfolio'] == {'core': ['atom-a'], 'supporting': ['atom-b'], 'context': []}
    assert right['focus_portfolio'] == {'core': [], 'supporting': [], 'context': ['atom-c', 'atom-d']}
    left_needs = _needs('atom-a') + _needs('atom-b')
    right_needs = []
    work.validate_payload(plan, 0, 2, {'needs': left_needs})
    work.validate_payload(plan, 2, 4, {'needs': right_needs})
    merged = left_needs + right_needs
    validate_evidence_need_bindings(needs=merged, focus=focus, atoms=atoms)
    with pytest.raises(ModelOutputError):
        work.validate_payload(plan, 0, 2, {'needs': _needs('atom-a') + _needs('atom-a')})


def test_capacity_diagnostic_is_deterministic_and_actionable():
    atoms = {'atoms': [{'atom_id': 'atom-a', 'technical_atom': {'condition': 'x'}}]}
    messages = evidence_query_messages({'core': ['atom-a'], 'supporting': [], 'context': []}, atoms)
    bound = request_token_upper_bound([
        {'role': 'system', 'content': messages['system']},
        {'role': 'user', 'content': messages['prompt']},
    ])
    diagnostic = evidence_query_capacity_diagnostic(messages, bound - 1)
    assert diagnostic['capability'] == 'evidence.query.plan'
    assert diagnostic['request_token_upper_bound'] == bound
    assert diagnostic['next_route'].startswith('deterministically shard atoms')
