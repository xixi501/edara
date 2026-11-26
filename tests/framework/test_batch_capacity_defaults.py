"""Capacity preview derives only explicitly supplied identities and performs no IO."""
from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import sqlite3
import urllib.request

import pytest

from edara.framework.execution.shared_capacity import defaults_for_configs, engine_identity, endpoint_identity, validate_manifest


def model(account='main', endpoint='https://api.example.invalid/v1/', credential='RESEARCH_API_KEY', **extra):
    return {'profile_id':'fixed-profile','model':'fixed-model','account_id':account,
            'base_url':endpoint,'credential_env':credential, **extra}


def compute(**extra):
    return {'endpoint':'unix:///var/run/docker.sock', 'limits':{'cpus':64, 'memory_bytes':2**40}, **extra}


def test_role_lists_and_subject_profiles_deduplicate_one_account_without_increasing_capacity():
    profile = model()
    configs = [{'policy_model_config':profile, 'review_model_configs':[deepcopy(profile),deepcopy(profile)],
        'roles':{'author':profile,'review':[profile]}, 'experiment_model_profiles':{'model':profile},
        'profiles':{'atomizer':profile}, 'models':{'judge':profile}, 'experiment':compute()},
        {'p2_model_config':profile, 'experiment':compute()}]
    before = deepcopy(configs)
    result = defaults_for_configs(configs)
    assert result['unresolved'] == []
    assert result['accounts'] == [{'account_id':'main','base_url':endpoint_identity(profile['base_url']),
                                  'credential_env':'RESEARCH_API_KEY','capacity':6,'aliases':[]}]
    assert {r['kind'] for r in result['resources']} == {'engine','build'}
    assert all(r['capacity'] == 1 for r in result['resources'])
    assert configs == before
    validate_manifest(result)


def test_account_aliases_merge_transitively_and_keep_each_explicit_credential_route():
    a = model('z-account', aliases=['named-account'])
    b = model('a-alias', 'https://API.EXAMPLE.INVALID:443/v1', 'RESEARCH_API_KEY')
    c = model('named-account', 'https://proxy.example.invalid/v1', 'PROXY_API_KEY')
    result = defaults_for_configs([{'model_config':a,'experiment':compute()},
                                  {'roles':{'critic':b,'judge':c},'experiment':compute()}])
    assert result['unresolved'] == []
    assert len(result['accounts']) == 2
    assert {r['account_id'] for r in result['accounts']} == {'a-alias'}
    assert all(r['aliases'] == ['named-account','z-account'] and r['capacity'] == 6 for r in result['accounts'])
    assert {(r['base_url'],r['credential_env']) for r in result['accounts']} == {
        ('https://api.example.invalid/v1','RESEARCH_API_KEY'),('https://proxy.example.invalid/v1','PROXY_API_KEY')}


def test_distinct_accounts_do_not_merge_on_endpoint_or_credential_name_alone():
    profiles = [model('one'),model('two',credential='ANOTHER_KEY'),
                model('three',endpoint='https://another.example.invalid')]
    result = defaults_for_configs({'review_model_configs':profiles,'experiment':compute()})
    assert len(result['accounts']) == 3
    assert all(row['capacity'] == 6 for row in result['accounts'])
    assert result['unresolved'] == []
    assert all(row['capacity'] == 3 for row in defaults_for_configs(
        {'review_model_configs':profiles,'experiment':compute()}, default_account_capacity=3)['accounts'])


def test_explicit_compute_devices_match_gate_identities_and_ssh_user_aliases():
    first = {'endpoint':'ssh://alice@COMPUTE.example.invalid:2222',
             'gpu_devices':['0','GPU-fixed','MIG-fixed/0/1'], 'limits':{'cpus':128}}
    second = {**first,'endpoint':'ssh://bob@compute.example.invalid:2222','gpu_devices':['GPU-fixed']}
    result = defaults_for_configs([{'roles':{'policy':model()},'experiment':first},
                                  {'model_config':model(),'experiment':second}])
    engine = engine_identity(first)
    assert engine == engine_identity(second)
    assert {row['identity'] for row in result['resources']} == {
        engine,engine+'#build',engine+'#gpu:0',engine+'#gpu:GPU-fixed',engine+'#gpu:MIG-fixed/0/1'}
    assert len({row['resource_id'] for row in result['resources']}) == 5
    assert all(row['capacity'] == 1 for row in result['resources'])
    assert result['unresolved'] == []


@pytest.mark.parametrize('devices', ['all', ['all'], [-1], 8])
def test_all_or_count_gpu_selection_never_invents_device_capacity(devices):
    result = defaults_for_configs([{'model_config':model(),'experiment':compute(gpu_devices=devices)}])
    assert {r['kind'] for r in result['resources']} == {'engine','build'}
    assert any(item['code'] in {'gpu_devices_unbounded','gpu_identity_invalid'} for item in result['unresolved'])
    assert all(item['path'].startswith('configs[0].experiment.gpu_devices') for item in result['unresolved'])


def test_missing_or_unresolved_profiles_report_diagnostics_without_fabricated_resources():
    configs = [{'policy_model_config':'mp-unresolved-reference','review_model_configs':[{'model':'model-without-account'}]},
               {'model_config':{'account_id':'named','base_url':'https://api.example.invalid'},
                'experiment_config':'compute-config.json'}, {}]
    result = defaults_for_configs(configs)
    assert result['accounts'] == [] and result['resources'] == []
    codes = {item['code'] for item in result['unresolved']}
    assert {'model_profile_unresolved','model_identity_missing','compute_not_configured','compute_identity_missing','models_not_configured'} <= codes
    assert defaults_for_configs(None)['unresolved'][0]['code'] == 'execution_config_invalid'


def test_invalid_endpoint_or_credential_values_are_diagnostics_not_projected_secrets():
    configs = [{'model_config':model(endpoint='https://user:secret@api.example.invalid?token=secret'),
                'experiment':{'endpoint':'ssh://'}},
               {'model_config':model(credential='not a variable secret value'),'experiment':compute()}]
    result = defaults_for_configs(configs)
    assert result['accounts'] == []
    assert {r['kind'] for r in result['resources']} == {'engine','build'}
    assert {'model_endpoint_invalid','credential_reference_invalid','compute_endpoint_invalid'} <= {item['code'] for item in result['unresolved']}
    assert 'secret' not in json.dumps(result)


def test_defaults_have_no_credential_file_database_network_or_hardware_reads(monkeypatch):
    config = {'policy_model_config':model(api_key='secret-value-never-projected', capacity=99),
              'experiment':compute(gpu_devices=['GPU-fixed']), 'batch_binding':{'registry_path':'do-not-read.db'}}
    original = deepcopy(config)
    class ForbiddenEnvironment:
        def __getitem__(self, key): raise AssertionError('Credential access is forbidden')
        def get(self, *args, **kwargs): raise AssertionError('Credential access is forbidden')
        def __contains__(self, key): raise AssertionError('Credential access is forbidden')
    def forbidden(*args, **kwargs): raise AssertionError('Capacity defaults must be pure')
    with monkeypatch.context() as blocked:
        blocked.setattr(os, 'environ', ForbiddenEnvironment())
        blocked.setattr(Path, 'open', forbidden)
        blocked.setattr(Path, 'read_text', forbidden)
        blocked.setattr(Path, 'resolve', forbidden)
        blocked.setattr(sqlite3, 'connect', forbidden)
        blocked.setattr(socket, 'create_connection', forbidden)
        blocked.setattr(urllib.request, 'urlopen', forbidden)
        result = defaults_for_configs([config])
    assert result['unresolved'] == []
    assert config == original and result['accounts'][0]['capacity'] == 6
    assert 'secret-value-never-projected' not in json.dumps(result)


def test_four_tier_canonical_roles_scanned_in_capacity_defaults():
    fast = model('fast-acct', 'https://fast.example.invalid/v1', 'FAST_KEY')
    author = model('author-acct', 'https://author.example.invalid/v1', 'AUTHOR_KEY')
    rev1 = model('rev1-acct', 'https://rev1.example.invalid/v1', 'REV1_KEY')
    rev2 = model('rev2-acct', 'https://rev2.example.invalid/v1', 'REV2_KEY')
    standby = model('standby-acct', 'https://standby.example.invalid/v1', 'STANDBY_KEY')
    arbiter = model('fast-acct', 'https://fast.example.invalid/v1', 'FAST_KEY')  # shares account with fast_extract

    cfg = {
        'fast_extract': fast,
        'author_reasoning': author,
        'review_panel': [rev1, rev2],
        'standby_review_panel': [standby],
        'arbiter': arbiter,
        'experiment': compute(),
    }
    result = defaults_for_configs([cfg])
    assert result['unresolved'] == []
    assert {(a['account_id'], a['base_url'], a['credential_env']) for a in result['accounts']} == {
        ('fast-acct', 'https://fast.example.invalid/v1', 'FAST_KEY'),
        ('author-acct', 'https://author.example.invalid/v1', 'AUTHOR_KEY'),
        ('rev1-acct', 'https://rev1.example.invalid/v1', 'REV1_KEY'),
        ('rev2-acct', 'https://rev2.example.invalid/v1', 'REV2_KEY'),
        ('standby-acct', 'https://standby.example.invalid/v1', 'STANDBY_KEY'),
    }
    assert all(a['capacity'] == 6 for a in result['accounts'])

    bad_cfg = {
        'fast_extract': 'mp-unresolved-ref',
        'author_reasoning': model('a', credential='bad secret value'),
        'review_panel': [],
        'experiment': compute(),
    }
    bad = defaults_for_configs([bad_cfg])
    codes = {item['code'] for item in bad['unresolved']}
    assert {'model_profile_unresolved', 'credential_reference_invalid'} <= codes
