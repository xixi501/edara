"""Failures from live diagnosis, reproduced without paid providers or run data."""
import json
import sqlite3

import pytest

from edara.framework.policy.failure_recovery import subject, blocked
from edara.framework.policy.offers import independent_output_work
from edara.framework.policy.supervision import mandatory_failure
from edara.framework.research.design_oversight import novelty_search_count


def view():
    return {
        'mandate': {'idea_portfolio': {'supervision_protocol': 'bounded-design/v1'}},
        'research_tree': {'active_version_ids': ['idea-a']},
        'task_failures': [{'failure_id': 'failure-a', 'category': 'engineering',
            'next_action': 'isolate_and_replan',
            'task': {'action': 'review_version', 'operation': None, 'targets': ['idea-a']}}],
    }


def test_required_review_failure_does_not_allow_material_acquisition_loop():
    current = view()
    assert mandatory_failure(current)['code'] == 'mandatory_action_unavailable'
    assert independent_output_work(current) is False


@pytest.mark.parametrize('category,next_action', [
    ('scientific_revision', 'revise_research'), ('source_unavailable', 'alternate_source'),
    ('state_changed', 'observe_and_choose')])
def test_normal_scientific_and_source_routes_do_not_become_engineering_stops(category, next_action):
    current = view()
    current['task_failures'][0].update(category=category, next_action=next_action)
    assert mandatory_failure(current) is None


def test_other_branch_and_legacy_configuration_are_not_silently_stopped():
    current = view()
    current['research_tree']['active_version_ids'] = ['idea-b']
    assert mandatory_failure(current) is None
    current = view()
    current['mandate']['idea_portfolio'] = {}
    assert mandatory_failure(current) is None


def test_different_candidates_and_assessment_inputs_have_distinct_failure_subjects():
    a = subject({'action': 'seek_evidence', 'parameters': {'novelty_version_id': 'idea-a'}})
    b = subject({'action': 'seek_evidence', 'parameters': {'novelty_version_id': 'idea-b'}})
    current = {'task_failures': [{'task': a, 'next_action': 'isolate_and_replan'}]}
    assert blocked(current, **{'action': a['action'], 'operation': a['operation'], 'targets': a['targets']})
    assert not blocked(current, b['action'], b['operation'], b['targets'])
    assert subject({'action': 'assess_evidence', 'parameters': {}, 'evidence_refs': ['e1'],
                    'problem_ids': ['p1']})['targets'] == ['e1', 'p1']


def test_current_child_job_is_not_a_second_novelty_search_slot():
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE jobs(job_id TEXT,parent_job_id TEXT)')
    conn.execute('CREATE TABLE policy_steps(action_job_id TEXT,decision_json TEXT,step_id TEXT,action TEXT)')
    for n in range(1, 4):
        conn.execute('INSERT INTO jobs VALUES(?,NULL)', (f'action-{n}',))
        conn.execute('INSERT INTO jobs VALUES(?,?)', (f'child-{n}', f'action-{n}'))
        conn.execute('INSERT INTO policy_steps VALUES(?,?,?,?)', (f'action-{n}',
            json.dumps({'parameters': {'novelty_lineage_id': 'lineage-a'}}), f'step-{n}', 'seek_evidence'))
        assert novelty_search_count(conn, 'lineage-a', f'child-{n}') == n - 1
    assert novelty_search_count(conn, 'lineage-a') == 3
    assert novelty_search_count(conn, 'lineage-b') == 0
    conn.close()
