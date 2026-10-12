from copy import deepcopy

import pytest

from edara.agent.proposal_response_protocol import repair_scope
from edara.agent.store_v2 import StateStoreError


def test_complete_leaf_diff_preserves_unaffected_siblings_and_inputs():
    old = dict(payload=dict(method='old', metric='unchanged'), alignment=[dict(path='/method')])
    new = dict(payload=dict(method='fixed', metric='rewritten'), alignment=[dict(path='/method')])
    saved = deepcopy((old, new))
    result = repair_scope(old, new, diagnostic_paths=['/payload/method'])
    assert result['allowed_paths'] == ['/payload/method']
    assert result['changes'] == [
        dict(path='/payload/method', operation='replace', before='old', after='fixed'),
        dict(path='/payload/metric', operation='replace', before='unchanged', after='rewritten')]
    assert result['out_of_scope'] == [result['changes'][1]]
    assert (old, new) == saved


def test_parent_scope_does_not_allow_sibling_prefix_or_other_list_item():
    old = dict(checks=[dict(test='a', reason='b'), dict(test='c')], checks_extra='x')
    new = dict(checks=[dict(test='A', reason='B'), dict(test='C')], checks_extra='X')
    result = repair_scope(old, new, diagnostic_paths=['/checks/0'])
    assert {row['path'] for row in result['changes']} == {
        '/checks/0/test', '/checks/0/reason', '/checks/1/test', '/checks_extra'}
    assert {row['path'] for row in result['out_of_scope']} == {'/checks/1/test', '/checks_extra'}


def test_add_remove_null_and_empty_containers_remain_distinct():
    old = dict(removed=None, changed=[], empty={}, stable=None)
    new = dict(added=None, changed=[dict(test='new')], empty={}, stable=None)
    result = repair_scope(old, new, diagnostic_paths=['/changed', '/added'])
    assert result['changes'] == [dict(path='/added', operation='add', after=None),
        dict(path='/changed/0/test', operation='add', after='new'),
        dict(path='/removed', operation='remove', before=None)]
    assert result['out_of_scope'] == [dict(path='/removed', operation='remove', before=None)]
    assert repair_scope({}, {'empty': []}, diagnostic_paths=['/empty'])['changes'] == [
        dict(path='/empty', operation='add', after=[])]


def test_changed_container_type_cannot_hide_behind_equal_leaf_paths():
    result = repair_scope(dict(field={'0': 'same'}), dict(field=['same']), diagnostic_paths=['/field/0'])
    assert result['out_of_scope'] == [dict(path='/field', operation='container_type',
        before_type='dict', after_type='list')]
    assert {row['operation'] for row in result['changes']} == {'container_type', 'remove', 'add'}


def test_root_diagnostic_does_not_authorize_whole_response_rewrite():
    result = repair_scope(dict(a=1, b=2), dict(a=3, b=4), diagnostic_paths=['', '/'])
    assert result['allowed_paths'] == [] and result['out_of_scope'] == result['changes']
    with pytest.raises(StateStoreError, match='explicit fields'):
        repair_scope(dict(a=1), dict(a=2), diagnostic_paths=[], coupled_paths=['/'])


def test_linked_changes_require_an_explicit_caller_path():
    old = dict(method='old', test='old')
    new = dict(method='new', test='new', coupled_paths=['/test'])
    result = repair_scope(old, new, diagnostic_paths=['/method'])
    assert {row['path'] for row in result['out_of_scope']} == {'/test', '/coupled_paths/0'}
    result = repair_scope(old, dict(method='new', test='new'), diagnostic_paths=['/method'], coupled_paths=['/test'])
    assert result['out_of_scope'] == [] and result['allowed_paths'] == ['/method', '/test']


def test_equivalent_supported_null_is_separate_from_scientific_diff():
    old = dict(assessments=[dict(checks=[dict(status='supported', verification=None),
                                       dict(status='unknown', verification=None)])])
    new = deepcopy(old)
    for row in new['assessments'][0]['checks']:
        row['verification'] = ''
    result = repair_scope(old, new, diagnostic_paths=[], operation='compare_hypotheses')
    assert result['changes'] == [dict(path='/assessments/0/checks/1/verification', operation='replace', before=None, after='')]
    assert result['out_of_scope'] == result['changes']
    assert old['assessments'][0]['checks'][0]['verification'] is None
    new['assessments'][0]['checks'][0].pop('verification')
    result = repair_scope(old, new, diagnostic_paths=[], operation='compare_hypotheses')
    assert any(row['operation'] == 'remove' for row in result['changes'])


def test_json_pointer_escaping_and_scalar_types_are_preserved():
    old = {'a/b': {'~flag': True, 'number': 1}}
    new = {'a/b': {'~flag': 1, 'number': 1.0}}
    result = repair_scope(old, new, diagnostic_paths=['/a~1b/~0flag'])
    assert {row['path'] for row in result['changes']} == {'/a~1b/~0flag', '/a~1b/number'}
    assert result['out_of_scope'][0]['path'] == '/a~1b/number'


@pytest.mark.parametrize('paths', ['/payload', ['relative'], ['/bad~'], ['/bad~2'], [None]])
def test_ambiguous_or_malformed_scope_is_rejected(paths):
    with pytest.raises(StateStoreError):
        repair_scope({}, {}, diagnostic_paths=paths)
