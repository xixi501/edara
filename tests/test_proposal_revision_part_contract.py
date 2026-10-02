"""Generic typed linked revisions share their final consumers and retain v1 replay."""
from copy import deepcopy
import pytest

from edara.agent.proposal_part_contract import (
    VERSION, VERSION_V2, PartContractError, describe_part, validate_part, apply_revision_patch,
)
from edara.agent.skill_contracts import canonical_sha256
from edara.agent.exploration_design import revise_linked_design
from test_proposal_linked_drafts_native import PATCHES, revision_manifest
from test_agent_proposal_composition import setup
from test_proposal_part_contract import parts, experiment


def dependencies():
    a, e, _, _, _ = setup()
    originals = dict(candidate=a['candidate'], method=a['method'], experiment=e,
        issues=[dict(issue_id='issue-generic-intervention')])
    manifest = revision_manifest(originals['issues'])
    return dict(originals=originals, manifest=manifest,
        effective=dict(candidate=deepcopy(a['candidate']), method=deepcopy(a['method'])))


def test_v1_explicit_and_default_shapes_remain_identical():
    assert describe_part('core') == describe_part('core', contract_version=VERSION)
    core = parts(experiment())[0]
    assert validate_part('core', core) is core
    assert validate_part('core', core, contract_version=VERSION) is core
    with pytest.raises(ValueError, match='Unsupported Proposal part'):
        describe_part('revision_manifest')
    with pytest.raises(Exception, match='Unsupported Proposal part contract version'):
        describe_part('core', contract_version='invented')


@pytest.mark.parametrize('mechanism', [
    'A cache admission threshold reduces repeated evictions under bursty traffic.',
    'A controlled light interval changes seedling growth under fixed moisture.',
])
def test_v2_upstream_merges_match_final_linked_consumer_across_topics(mechanism):
    dep = dependencies()
    snapshot = deepcopy(dep)
    hypothesis = {'mechanism': mechanism}
    method = PATCHES['revision_method']
    validate_part('revision_manifest', dep['manifest'], dict(originals=dep['originals']), contract_version=VERSION_V2)
    candidate = apply_revision_patch('revision_hypothesis', hypothesis, dep)
    dep['effective']['candidate'] = candidate
    revised_method = apply_revision_patch('revision_method', method, dep)
    assert candidate['revision'] == dep['originals']['candidate']['revision'] + 1
    assert candidate['parent_candidate_id'] == dep['originals']['candidate']['candidate_id']
    assert revised_method['candidate_sha256'] == canonical_sha256(candidate)
    assert candidate['assumptions'] == dep['originals']['candidate']['assumptions']
    payload = dict(hypothesis=hypothesis, method=method, experiment=None,
        responses=dep['manifest']['responses'], reason=dep['manifest']['reason'])
    _, expected = revise_linked_design(**{k: dep['originals'][k] for k in ('candidate', 'method', 'experiment', 'issues')}, payload=payload)
    assert candidate == expected['hypothesis']
    assert revised_method == expected['method']
    assert dep['originals'] == snapshot['originals']
    assert dep['manifest'] == snapshot['manifest']
    desc = describe_part('revision_method', dependencies=dep, contract_version=VERSION_V2)
    assert desc['owns'] == ['formalism']
    assert desc['depends_on'] == ['revision_manifest', 'revision_hypothesis']
    assert desc['output_schema']['properties']['formalism']['maxLength'] == 65536


@pytest.mark.parametrize('part, bad, path', [
    ('revision_hypothesis', {'mechanism': []}, '/mechanism'),
    ('revision_hypothesis', {'mechanism': ''}, '/mechanism'),
    ('revision_method', {'formalism': 3}, '/formalism'),
    ('revision_method', {'formalism': 'valid', 'method_id': 'model-chosen'}, '/method_id'),
])
def test_v2_patch_errors_have_exact_field_owner(part, bad, path):
    dep = dependencies()
    with pytest.raises(PartContractError) as caught:
        validate_part(part, bad, dep, contract_version=VERSION_V2)
    assert any(i['path'] == path and i['owner'] == part and i['kind'] == 'structural' for i in caught.value.issues)


def test_v2_patch_lists_preserve_final_consumer_empty_and_required_rules():
    dep = dependencies()
    dep['manifest']['changed_fields']['hypothesis'] = ['assumptions', 'unknowns']
    validate_part('revision_hypothesis', dict(assumptions=[], unknowns=[]), dep, contract_version=VERSION_V2)
    dep['manifest']['changed_fields']['method'] = ['inputs']
    with pytest.raises(PartContractError) as caught:
        validate_part('revision_method', {'inputs': []}, dep, contract_version=VERSION_V2)
    assert caught.value.issues[0]['path'] == '/inputs'


def test_v2_manifest_checks_issue_binding_and_dependency_closure():
    dep = dependencies()
    bad = deepcopy(dep['manifest'])
    bad['changed_fields']['experiment'] = ['analysis_plan']
    bad['responses'][0]['issue_id'] = 'unknown-issue'
    with pytest.raises(PartContractError) as caught:
        validate_part('revision_manifest', bad, dict(originals=dep['originals']), contract_version=VERSION_V2)
    assert {i['path'] for i in caught.value.issues} == {'/responses', '/changed_fields/experiment'}
    assert all(i['owner'] == 'revision_manifest' for i in caught.value.issues)


def test_v2_manifest_preserves_unselected_shared_science():
    from edara.agent.proposal_composition import scientific_manifest_from_base
    dep = dependencies()
    manifest = dep['manifest']
    manifest['changed_fields'] = dict(hypothesis=[], method=[], experiment=['analysis_plan', 'measurements'])
    manifest['scientific_manifest'] = scientific_manifest_from_base(dep['originals']['experiment'])
    manifest['scientific_manifest']['sampling']['planned_item_count'] += 1
    with pytest.raises(PartContractError) as caught:
        validate_part('revision_manifest', manifest, dict(originals=dep['originals']), contract_version=VERSION_V2)
    assert caught.value.issues == [dict(path='/scientific_manifest/sampling/planned_item_count',
        code='frozen_binding', message='Value differs from its frozen dependency.', owner='revision_manifest', kind='structural')]


def test_v2_no_scientific_change_does_not_authorize_arbitrary_local_repair():
    dep = dependencies()
    dep['manifest']['changed_fields'] = dict(hypothesis=[], method=[], experiment=[])
    with pytest.raises(PartContractError) as caught:
        validate_part('revision_manifest', dep['manifest'], dict(originals=dep['originals']), contract_version=VERSION_V2)
    assert all(i['owner'] is None and i['kind'] == 'scientific_revision' for i in caught.value.issues)


def test_v2_unknown_consumer_error_cannot_license_a_whole_patch(monkeypatch):
    import edara.agent.proposal_contracts as contracts
    from edara.errors import ArtifactValidationError
    def unexplained(**kwargs):
        raise ArtifactValidationError('New scientific lineage constraint needs independent resolution.')
    monkeypatch.setattr(contracts, 'build_hypothesis_candidate', unexplained)
    with pytest.raises(PartContractError) as caught:
        validate_part('revision_hypothesis', PATCHES['revision_hypothesis'], dependencies(), contract_version=VERSION_V2)
    assert all(i['owner'] is None and i['kind'] == 'scientific_revision' for i in caught.value.issues)


def test_v2_core_requires_current_complete_upstream_identities():
    dep = dependencies()
    core = parts(experiment())[0]
    candidate = apply_revision_patch('revision_hypothesis', PATCHES['revision_hypothesis'], dep)
    dep['effective']['candidate'] = candidate
    method = apply_revision_patch('revision_method', PATCHES['revision_method'], dep)
    validate_part('core', core, dict(upstream=dict(candidate=candidate, method=method)), contract_version=VERSION_V2)
    for bad in ({}, dict(upstream=dict(candidate=candidate, method=dep['originals']['method']))):
        with pytest.raises(PartContractError) as caught:
            validate_part('core', core, bad, contract_version=VERSION_V2)
        assert all(i['owner'] is None and i['kind'] == 'dependency' for i in caught.value.issues)


def test_v2_hypothesis_only_revision_rebinds_method_without_model_patch():
    from edara.agent.proposal_part_contract import rebind_revision_method
    dep = dependencies()
    candidate = apply_revision_patch('revision_hypothesis', PATCHES['revision_hypothesis'], dep)
    original = deepcopy(dep['originals']['method'])
    method = rebind_revision_method(original, candidate)
    assert method['candidate_sha256'] == canonical_sha256(candidate)
    assert method['method_id'] != original['method_id']
    assert {k:v for k,v in method.items() if k not in {'candidate_sha256','method_id'}} == {
        k:v for k,v in original.items() if k not in {'candidate_sha256','method_id'}}
    assert original == dep['originals']['method']


@pytest.mark.parametrize('field, value, owner, path', [
    ('hypothesis', {'mechanism': []}, 'revision_hypothesis', '/mechanism'),
    ('method', {'formalism': ''}, 'revision_method', '/formalism'),
    ('reason', '', 'revision_manifest', '/reason'),
])
def test_v2_final_linked_diagnostics_map_exact_fields(field, value, owner, path):
    from edara.agent.proposal_part_contract import diagnose_linked
    dep = dependencies()
    payload = dict(hypothesis=PATCHES['revision_hypothesis'], method=PATCHES['revision_method'],
        experiment=None, responses=dep['manifest']['responses'], reason=dep['manifest']['reason'])
    payload[field] = value
    found = diagnose_linked(**dep['originals'], payload=payload)
    assert any(i['path'] == path and i['owner'] == owner for i in found)


def test_v2_final_linked_diagnostics_route_experiment_and_unknown_consumer(monkeypatch):
    from edara.agent.proposal_part_contract import diagnose_linked
    from edara.errors import ArtifactValidationError
    import edara.agent.exploration_design as linked
    dep = dependencies()
    e = experiment()
    dep['originals']['experiment'] = e
    payload = dict(hypothesis=PATCHES['revision_hypothesis'], method=PATCHES['revision_method'],
        experiment={'procedures':deepcopy(e['procedures'])}, responses=dep['manifest']['responses'], reason=dep['manifest']['reason'])
    payload['experiment']['procedures'][0]['parameters'] = [dict(name='',value='one')]
    found = diagnose_linked(**dep['originals'], payload=payload)
    assert any(i['path']=='/procedures/0/parameters/0/name' and i['owner']=='procedures' for i in found)
    payload['experiment'] = None
    def opaque(**kwargs):
        raise ArtifactValidationError('Unclassified scientific relationship requires new review.')
    monkeypatch.setattr(linked,'revise_linked_design',opaque)
    found = diagnose_linked(**dep['originals'], payload=payload)
    assert found and all(i['owner'] is None and i['kind']=='scientific_revision' for i in found)
