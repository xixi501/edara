import json
from copy import deepcopy

import pytest

from edara.agent import context_list_work as work
from edara.agent.output_feedback import ModelOutputError
from edara.agent.store_v2 import StateStoreError


def plan(capability, **body):
    return dict(capability_id=capability, prompt=json.dumps(dict(instructions='Keep all constraints.', **body)),
        operation_id='invocation:model:proposer:0', state_ref={'sequence': 7}, source_hashes=['source'],
        implementation='context-manager/v1')


def test_frozen_work_preserves_sources_quota_and_shared_constraints():
    original = plan('literature.atom.extract', max_atoms=5, roles=['boundary_constraint'],
        candidate={'id': 'source'}, source_clauses=[dict(chunk_id=str(i), source_clauses=[f'condition {i}']) for i in range(3)])
    before = deepcopy(original)
    assert work.split(original, 0, 3) == ((0, 1), (1, 3))
    left, right = (work.partition(original, *interval) for interval in work.split(original, 0, 3))
    assert left['max_atoms'] + right['max_atoms'] == 5
    assert left['roles'] == right['roles'] == ['boundary_constraint']
    assert left['source_clauses'] + right['source_clauses'] == json.loads(original['prompt'])['source_clauses']
    assert work.batch_id(original, 0, 1) != work.batch_id(original, 1, 3)
    changed = dict(original, source_hashes=['another-version'])
    assert work.batch_id(original, 0, 1) != work.batch_id(changed, 0, 1)
    assert work.split(original, 0, 1) == ()
    assert original == before


def test_statement_partition_keeps_global_source_indices():
    original = plan('evidence.statement.extract', evidence_gap={'constraint': 'negative finding'},
        chunks=[dict(source_index=i, text=f'Non-repeating source {i}') for i in range(4)])
    assert work.partition(original, 2, 4)['chunks'][0]['source_index'] == 2
    work.validate_payload(original, 2, 4, {'statements': [{'source_index': 3, 'statement': 'negative', 'qualifiers': []}]})
    with pytest.raises(ModelOutputError, match='source identity'):
        work.validate_payload(original, 2, 4, {'statements': [{'source_index': 0}]})


def test_literature_screen_partitions_candidates_and_preserves_global_context():
    candidates = [
        {'candidate_id': f'c{i}', 'abstract': f'abstract {i}', 'title': f'title {i}', 'year': 2024}
        for i in range(4)
    ]
    original = plan('literature.screen', scope={'topic': 'risk'},
                    query_context=[{'query_id': 'q1', 'purpose': 'candidate_discovery'}],
                    candidates=candidates)
    assert work.split(original, 0, 4) == ((0, 2), (2, 4))
    left = work.partition(original, 0, 2)
    assert left['scope'] == original_body(original)['scope']
    assert left['query_context'] == original_body(original)['query_context']
    assert [item['candidate_id'] for item in left['candidates']] == ['c0', 'c1']
    work.validate_payload(original, 0, 2, {
        'items': [
            {'candidate_id': 'c1', 'verdict': 'support_only', 'reason_code': 'transferable'},
            {'candidate_id': 'c0', 'verdict': 'rejected', 'reason_code': 'off_topic'},
        ],
        'revision_requests': [], 'status': 'accepted', 'reason_code': 'screening_completed',
    })


def original_body(value):
    return json.loads(value['prompt'])


@pytest.mark.parametrize('rows', [[], [{'atom_id': 'a'}, {'atom_id': 'a'}], [{'atom_id': 'z'}]])
def test_review_requires_exact_frozen_coverage(rows):
    original = plan('literature.atom.review', atoms=[{'atom_id': 'a'}, {'atom_id': 'b'}])
    with pytest.raises(ModelOutputError, match='missing, repeated or wrong-source'):
        work.validate_payload(original, 0, 1, {'items': rows})


def test_relation_partition_never_repairs_pairs_by_repairing_selection():
    pairs = [dict(target_atom={'atom_id': f'a{i}'}, statement={'statement_sha256': str(i)},
                  requested_need='conflict_failure', expected_relation='contradicts') for i in range(3)]
    original = plan('evidence.relation.review', pairs=pairs)
    assert work.partition(original, 1, 3)['pairs'] == pairs[1:]
    work.validate_payload(original, 1, 3, {'relations': [
        dict(target_atom_id=f'a{i}', statement_sha256=str(i), requested_need='conflict_failure')
        for i in (2, 1)
    ]})
    with pytest.raises(ModelOutputError):
        work.validate_payload(original, 1, 3, {'relations': [
            dict(target_atom_id='a1', statement_sha256='2', requested_need='conflict_failure')
        ]})


def test_duplicate_source_work_is_a_program_error():
    original = plan('literature.atom.review', atoms=[{'atom_id': 'a'}] * 2)
    with pytest.raises(StateStoreError, match='repeats'):
        work.work(original)


def test_late_candidate_feedback_keeps_its_actual_batch_call():
    from types import SimpleNamespace
    from edara.agent.output_feedback import validate_items
    from edara.errors import ArtifactValidationError
    def invalid(row):
        raise ArtifactValidationError('Repeated source clause in this batch.')
    model = SimpleNamespace(call_ids=['first-batch', 'second-batch'])
    with pytest.raises(ModelOutputError) as raised:
        validate_items(model, 'atoms', [{}], invalid, candidate_source_call_id='first-batch')
    assert raised.value.candidate_source_call_id == 'first-batch'


def test_review_merge_follows_frozen_order_without_rewriting_raw_response():
    from edara.agent.research_list import ordered_rows
    body = dict(atoms=[dict(atom_id='a'), dict(atom_id='b')])
    payload = dict(items=[dict(atom_id='b'), dict(atom_id='a')])
    before = deepcopy(payload)
    rows = ordered_rows(body, payload, payload['items'])
    assert [row['atom_id'] for row in rows] == ['a', 'b']
    assert payload == before
