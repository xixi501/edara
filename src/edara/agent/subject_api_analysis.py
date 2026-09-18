"""Deterministic coverage checks for raw subject-model responses.

This module deliberately does not interpret numbers returned by the subject
model.  It only verifies that the frozen request grid was observed exactly
once per replicate and that each response has a durable raw artifact.
"""
from __future__ import annotations

from collections import Counter
from typing import Mapping

from edara.errors import ArtifactValidationError

COLLECTION_COVERAGE_SCHEMA = 'edara.subject-coverage/v1'


def check_collection_coverage(records, *, items, conditions, agents, repetitions):
    """Require exactly the frozen item/condition/replicate/agent/round grid."""
    dimensions = ('item_id', 'condition_id', 'replicate', 'agent_id', 'round')
    expected = {(item, condition['condition_id'], replicate, agent, round_number)
                for item in items for condition in conditions
                for replicate in range(repetitions) for agent in agents
                for round_number in range(condition['rounds'])}
    size = len(items) * repetitions * len(agents) * sum(row['rounds'] for row in conditions)
    if len(expected) != size:
        raise ArtifactValidationError('Subject collection coverage dimensions are duplicated.')
    observed, issues = Counter(), []
    for row in records:
        key = tuple(row.get(field) for field in dimensions)
        if any(type(key[index]) is not str for index in (0, 1, 3)) or any(
                type(key[index]) is not int for index in (2, 4)):
            raise ArtifactValidationError('Subject collection coverage identity is invalid.')
        observed[key] += 1
        group = dict(zip(dimensions, key))
        if key not in expected:
            issues.append(dict(group, kind='unexpected_group'))
        if row.get('status') != 'completed':
            issues.append(dict(group, kind='response_status', status=row.get('status')))
        elif any(not isinstance(row.get(field), str) or len(row[field]) != 64
                 or any(char not in '0123456789abcdef' for char in row[field]) for field in (
                     'request_sha256', 'response_sha256', 'provider_raw_sha256', 'model_content_sha256')):
            issues.append(dict(group, kind='response_binding'))
    for key in sorted(expected):
        if observed[key] != 1:
            issues.append(dict(zip(dimensions, key), kind='missing_group' if not observed[key]
                               else 'duplicate_group', count=observed[key]))
    return dict(schema_version=COLLECTION_COVERAGE_SCHEMA, expected_count=len(expected),
                observed_count=len(records), complete=not issues, issues=issues)


def validate_collection_coverage(value):
    fields = {'schema_version', 'expected_count', 'observed_count', 'complete', 'issues'}
    if not isinstance(value, Mapping) or set(value) != fields or value['schema_version'] != COLLECTION_COVERAGE_SCHEMA:
        raise ArtifactValidationError('Subject collection coverage fields differ.')
    if (any(type(value[field]) is not int or value[field] < 0 for field in ('expected_count', 'observed_count'))
            or type(value['complete']) is not bool or not isinstance(value['issues'], list)
            or value['complete'] != (not value['issues'] and value['expected_count'] == value['observed_count'])):
        raise ArtifactValidationError('Subject collection coverage status differs from its counts and issues.')
    return dict(value)
