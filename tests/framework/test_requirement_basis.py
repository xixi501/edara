from copy import deepcopy
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.topic.requirement_basis import validate
from edara.framework.topic.models import project_constraints, CONSTRAINT_POLICY


def entries():
    return {'scope': {'origin': 'research_focus', 'source_ref': 'user_topic', 'quote': '',
                      'reason': 'Choose one coherent test informed by all supplied background insights.'},
            'rq:rq-1': {'origin': 'scientific_necessity', 'source_ref': 'scope', 'quote': '',
                        'reason': 'This question defines the selected testable claim.'},
            'validation:val-1': {'origin': 'scientific_necessity', 'source_ref': 'rq:rq-1', 'quote': '',
                                'reason': 'The comparison distinguishes the proposed explanation.'}}


def test_focus_and_scientific_necessity_are_not_promoted_to_user_requirements():
    basis = entries()
    assert validate(basis, basis, basis, {'user_topic': 'Propose one hypothesis from the provided backgrounds.'}) == basis
    projected = project_constraints({'constraint_policy_version': CONSTRAINT_POLICY, 'constraint_records': [],
        'requirement_basis_protocol': 'requirement-basis/v1', 'requirement_basis': basis}, 'method')
    assert projected['user_constraints'] == []
    assert projected['requirement_basis'] == basis


@pytest.mark.parametrize('failure', ['cycle', 'invented_quote', 'missing_basis', 'optional_required'])
def test_invalid_provenance_fails_without_a_scientific_approval(failure):
    basis = entries()
    keys = set(basis)
    if failure == 'cycle':
        basis['scope']['source_ref'] = 'validation:val-1'
    elif failure == 'invented_quote':
        basis['scope'].update(origin='user_requirement', quote='Must test every background task')
    elif failure == 'missing_basis':
        del basis['scope']
    else:
        basis['scope']['origin'] = 'optional_extension'
    with pytest.raises(FrameworkError):
        validate(basis, keys, keys, {'user_topic': 'Propose one hypothesis.'})


def test_explicit_user_multi_objective_requirement_is_preserved():
    basis = entries()
    text = 'Study both populations.'
    basis['scope'].update(origin='user_requirement', quote=text)
    assert validate(basis, basis, basis, {'user_topic': text})['scope']['origin'] == 'user_requirement'


def test_background_identity_is_valid_focus_but_not_user_requirement():
    from edara.framework.topic.requirement_basis import input_directory
    import json
    inputs = input_directory('One hypothesis.', [], json.dumps({'references': [
        {'reference_id': 'background-1', 'abstract': 'Original scientific background.'}]}))
    basis = entries()
    basis['scope'].update(source_ref='background-1', quote='Original scientific background.')
    assert validate(basis, basis, basis, inputs) == basis
    basis['scope']['origin'] = 'user_requirement'
    with pytest.raises(FrameworkError):
        validate(basis, basis, basis, inputs)


def test_additional_scope_provenance_is_preserved_without_phantom_duties():
    basis=entries()
    keys=set(basis)
    basis['scope:delivery']={'origin':'user_requirement','source_ref':'user_topic',
        'quote':'One hypothesis.', 'reason':'Preserve an original delivery constraint.'}
    assert validate(basis,keys,keys,{'user_topic':'One hypothesis.'}) == basis
    basis['rq:rq-99']=basis['scope:delivery']
    with pytest.raises(FrameworkError):
        validate(basis,keys,keys,{'user_topic':'One hypothesis.'})


def test_source_context_matches_the_actual_planner_wire_field():
    from edara.framework.topic.requirement_basis import input_directory
    context='Supplied original background.'
    inputs=input_directory('One hypothesis.', [], context)
    assert inputs['source_context']==context
    basis=entries();basis['scope']['source_ref']='source_context'
    assert validate(basis,basis,basis,inputs)==basis
    basis['scope'].update(origin='user_requirement',quote=context)
    with pytest.raises(FrameworkError):validate(basis,basis,basis,inputs)


def test_out_of_scope_is_valid_user_requirement_provenance():
    from edara.framework.topic.requirement_basis import input_directory
    inputs = input_directory('One hypothesis.', ['Budget <= 200h'], None, ['Experiment execution and private resources.'])
    assert inputs['out_of_scope:0'] == 'Experiment execution and private resources.'
    basis = entries()
    keys = set(basis)
    basis['scope:no-execution'] = {
        'origin': 'user_requirement',
        'source_ref': 'out_of_scope:0',
        'quote': 'Experiment execution and private resources.',
        'reason': 'Preserve explicit user out-of-scope boundary.',
    }
    assert validate(basis, keys, keys, inputs) == basis
    # Exact quote is still enforced on out_of_scope
    basis['scope:no-execution']['quote'] = 'Invented scope exclusion'
    with pytest.raises(FrameworkError, match="exact original-input quotation from 'out_of_scope:0'"):
        validate(basis, keys, keys, inputs)


def test_user_requirement_rejects_source_context_with_explicit_diagnostic_and_schema_narrowing():
    from edara.framework.execution import shape_recovery as shape
    from edara.framework.execution.output_catalog import contract_for_call
    from edara.framework.topic.requirement_basis import input_directory

    inputs = input_directory('Propose one concrete test.', ['Budget <= 200h'], 'Title: Propose one concrete test.\nBackground.')
    basis = entries()
    basis['scope'].update(origin='user_requirement', source_ref='source_context', quote='Propose one concrete test.')
    with pytest.raises(FrameworkError, match="cannot cite non-user source_ref 'source_context'"):
        validate(basis, set(basis), set(basis), inputs)

    # StartupBriefV2 contract enforces the conditional pattern on Basis and composes with output-correction/v14.
    contract = contract_for_call('topic_plan_v2', '{}')
    brief_raw = {
        'topic': 'Propose one concrete test.',
        'problem_scope': 'Design one concrete test.',
        'problem_questions': ['Does the mechanism improve reliability?'],
        'validation_requirements': ['Compare against baseline on primary metric.'],
        'optional_extensions': [],
        'query_directions': [{'name': 'TTA', 'queries': ['test-time adaptation reliability']}],
        'inclusion': [],
        'exclusion': [],
        'min_papers': 3,
        'max_papers': 12,
        'requirement_basis': basis,
    }
    proto, specs = shape._choose_protocol(brief_raw, contract)
    assert proto == shape.CONSTRAINT_PROTOCOL
    assert [s['field'] for s in specs] == ['/requirement_basis/scope/source_ref']
    assert 'user_topic' in specs[0]['schema']['pattern']
