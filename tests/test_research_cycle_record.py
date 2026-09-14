import pytest

from edara.errors import ArtifactValidationError
from edara.agent.research_cycle import build_cycle_record, validate_cycle_record


def test_cycle_record_binds_parent_result_and_action():
    digest = 'a' * 64
    record = build_cycle_record(
        source_state_ref={'schema_version': 'edara.agent-state-ref/v2', 'run_id': 'r', 'sequence': 1, 'sha256': digest},
        result_review={'result_sha256': digest, 'execution_card_sha256': 'b' * 64},
        action='revise_proposal', reason='The result review identified a defined issue.',
        next_objective='Revise the affected method.', created_at='2026-09-14T00:00:00Z')
    assert validate_cycle_record(record)['action'] == 'revise_proposal'
    assert record['execution_status'] == 'pending'
    assert record['paper_status'] == 'pending'


def test_cycle_record_rejects_unbound_parent():
    with pytest.raises(ArtifactValidationError):
        build_cycle_record(source_state_ref={'schema_version': 'edara.agent-state-ref/v2', 'run_id': 'r', 'sequence': 1, 'sha256': 'a' * 64},
            result_review={'result_sha256': 'bad', 'execution_card_sha256': 'b' * 64},
            action='stop', reason='stop', next_objective=None)
