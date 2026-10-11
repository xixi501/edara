"""Pre-preparation inputs do not pretend that future artifacts already exist."""
from copy import deepcopy
import json

import pytest

from edara.agent.scientific_definition import diagnostics
from edara.agent.scientific_skills import messages


@pytest.mark.parametrize('capability', ['science.define', 'science.review'])
def test_stage_contract_is_prospective_without_mutating_sources(capability):
    from test_proposal_rubrics_science import fixture
    _, data, sources = fixture()
    before = deepcopy((data, sources))
    old = json.loads(messages(capability, data, sources, current_sources=True)['prompt'])
    new = json.loads(messages(capability, data, sources, current_sources=True, stage_aware=True)['prompt'])
    assert 'stage_contract' not in old
    assert new['sources'] == old['sources'] and new['experiment_commitment'] == old['experiment_commitment']
    assert (data, sources) == before
    assert 'absence alone is not a source defect' in new['stage_contract']['deferred']
    assert 'not an observed prepared count' in new['stage_contract']['independent_samples']
    assert 'report the missing definition to its source author' in new['stage_contract']['independent_samples']


def test_deferred_plan_binding_becomes_a_real_check_when_plan_exists():
    from test_scientific_feasibility import definition, sources
    d, s = definition(), sources()
    d['parameters']['unit']['bindings'].append(dict(source='experiment', path='/unit'))
    assert diagnostics(d, s) == []
    assert diagnostics(d, dict(s, experiment={'unit': 'item'})) == []
    found = diagnostics(d, dict(s, experiment={'unit': 'agent'}))
    assert len(found) == 1 and found[0]['code'] == 'scientific_parameter_conflict'
    assert found[0]['source'] == 'experiment'


def test_actual_source_conflicts_and_saved_author_issues_still_block():
    from test_scientific_feasibility import definition, sources
    d, s = definition(), sources()
    s['method']['unit'] = 'agent'
    issue = dict(code='missing_definition', owner='method', source='method', path='/unit',
                 message='The planned independent experimental units are not defined.')
    d['source_diagnostics'] = [issue]
    before = deepcopy((d, s))
    found = diagnostics(d, s)
    assert found[0] == issue and found[1]['code'] == 'scientific_parameter_conflict'
    assert (d, s) == before
