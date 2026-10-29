import copy
import json

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments import store
from edara.framework.experiments.effects import EffectService
from edara.framework.experiments.preparation import PreparationCoordinator, readiness
from edara.framework.experiments.resources import ResourceService
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.science_models import MandatePolicy
from tests.framework.experiment_fixture import setup, make_version, implementation, JSONClient, Backend
from tests.framework.test_experiment_effects import job
from tests.framework.test_research_versions import research, approve
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_preparation_tools import policy


def prepare_authority(research, *, models=False):
    db, svc, contract = research
    experiments, base, proposal, old = setup(research)
    plan = base
    if models:
        payload = copy.deepcopy(base['payload'])
        payload['protocol'] = [{'node_id': 'preflight', 'kind': 'compute', 'purpose': 'Check frozen inputs'},
            {'node_id': 'measure', 'kind': 'model', 'purpose': 'Measure independent input', 'user': 'Return the observation',
             'dependencies': ['preflight']}]
        plan = make_version(svc, contract, 'experiment_plan', payload, [proposal['version_id']], artifact='model-plan')
        approve(db, svc, plan)
    science = PolicyScienceService(db.conn)
    narrow = MandatePolicy.model_validate({k: old[k] for k in MandatePolicy.model_fields if k in old}).model_dump(mode='json')
    narrow['allowed_actions'] = ['inspect', 'author_artifact', 'review_version', 'conclude', 'request_user_input']
    with store.transaction(db.conn):
        original = science._save_mandate({**narrow, 'topic_contract_version': contract['version_id']}, old['mandate_version'])
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode': 'local'}) as execution:
        authorized = experiments.authorize({'job_id': execution['execution_id'], 'scope': 'preparation',
            'expected_plan_version': plan['version_id'], 'expected_mandate_version': original['mandate_version'],
            'idempotency_key': 'prepare-authority', 'reason': 'Authorize preparation without subjects'})
    return experiments, plan, authorized['mandate']


class ReceiptBackend(Backend):
    def __init__(self, conn):
        super().__init__()
        self.effects = EffectService(conn)
        self.effects.initialize()

    def record(self, job_id, kind, request, result):
        identity = 'fixture-effect-' + store.digest([kind, request])
        effect = self.effects.prepare(identity, job_id=job_id, kind=kind, request=request)
        if effect['result']:
            return effect['result']
        self.effects.claim(identity, job_id=job_id)
        value = {**result, 'effect_id': identity}
        self.effects.capture(identity, value, cost_microusd=0)
        return value

    def prepare_image(self, job_id, image_reference, max_bytes):
        return self.record(job_id, 'environment_prepare', {'image_ref': image_reference, 'max_bytes': max_bytes},
            {'status': 'succeeded', 'image_id': 'sha256:' + 'b' * 64})

    def build_environment(self, job_id, recipe, materials):
        return self.record(job_id, 'environment_prepare', {'recipe': recipe, 'materials': materials},
            {'status': 'succeeded', 'installation_verified': True, 'image_id': 'sha256:' + 'c' * 64,
             'environment_id': 'fixture-built-environment', 'input_binding': recipe['input_binding']})

    def run(self, job_id, request, **kwargs):
        if request['task_kind'] == 'preflight':
            value = {'status': 'succeeded', 'output': {'ready': True}}
        else:
            value = super().run(job_id, request, **kwargs)
        return self.record(job_id, 'docker', {'program': request}, value)


def config(models=False):
    value = {'mode': 'fake', 'authorization_scope': 'preparation', 'preparation': policy(),
        'experiment': {'endpoint': 'unix:///fixture.sock', 'image_id': 'sha256:' + 'a' * 64,
                      'environment_id': 'fixture-environment', 'cost_per_hour_microusd': 0}}
    if models:
        value['experiment_model_profiles'] = {'subject': _profile().model_dump(mode='json')}
    return value


def test_preparation_authority_does_not_grant_execution_or_reset_budget(research):
    db, svc, _ = research
    experiments, plan, mandate = prepare_authority(research)
    assert 'implement_experiment' in mandate['allowed_actions']
    assert 'execute_experiment' not in mandate['allowed_actions']
    assert experiments._check_plan(plan['version_id'], mandate['mandate_version'], action='implement_experiment')
    with pytest.raises(FrameworkError, match='does not include'):
        experiments._check_plan(plan['version_id'], mandate['mandate_version'])
    assert not RuntimeService(db.conn).budget()['initialized']


def test_preparation_fixed_agent_downloads_builds_checks_and_stops_before_subjects(research, monkeypatch):
    db, svc, _ = research
    experiments, plan, mandate = prepare_authority(research, models=True)
    before = copy.deepcopy(svc.get_version(plan['version_id']))
    backend = ReceiptBackend(db.conn)
    monkeypatch.setattr(ResourceService, '_public_url', staticmethod(lambda url: None))
    sends = []
    transport = httpx.MockTransport(lambda request: (sends.append(str(request.url)) or httpx.Response(200, content=b'fixture data')))

    def choose(packet):
        history = packet['history']
        if not history:
            return {'action': 'fetch_file', 'reason': 'Acquire fixed public fixture',
                    'parameters': {'url': 'https://fixture.invalid/data', 'purpose': 'Build fixture material'}}
        if len(history) == 1:
            return {'action': 'prepare_environment', 'reason': 'Build isolated fixture environment',
                'parameters': {'image_reference': 'fixture:latest', 'plan_version_id': plan['version_id'],
                    'materials': [{'resource_id': history[0]['outcome']['resource_id'], 'path': 'data.txt'}],
                    'imports': ['json'], 'commands': [['python', '-c', 'import json']]}}
        if len(history) == 2:
            impl = implementation(plan['version_id'])
            impl['environment'] = {'environment_id': history[1]['outcome']['id']}
            impl['files']['preflight.py'] = '# independent synthetic precheck\n'
            impl['protocol_mapping']['preflight'] = 'preflight.py'
            impl['node_schemas'] = {'preflight': {'input': {'type': 'object'}, 'output': {'type': 'object', 'required': ['ready']}}}
            impl['execution_schedule'] = {'plan_version_id': plan['version_id'],
                'slots': [{'slot_id': 'm-u1', 'node_id': 'measure', 'profile_version': 'subject', 'unit_id': 'u1', 'condition': 'observed'}],
                'max_calls_by_profile': {'subject': 1}}
            return {'action': 'submit_implementation', 'reason': 'Submit faithful fixed implementation', 'implementation': impl}
        bundle = next(h['outcome']['id'] for h in history if h['action'] == 'submit_implementation')
        if len(history) == 3:
            return {'action': 'run_preflight', 'reason': 'Compute and bind original prerequisite',
                    'parameters': {'implementation_id': bundle, 'node_id': 'preflight', 'input': {'fixture': True}}}
        if len(history) == 4:
            return {'action': 'verify_implementation', 'reason': 'Obtain independent technical verification',
                    'parameters': {'implementation_id': bundle}}
        return {'action': 'finish', 'reason': 'Deliver exact preparation with separate execution still required',
                'parameters': {'implementation_id': bundle}}

    author = JSONClient(db, choose)
    reference = JSONClient(db, {'files': {'reference.py': '# separate math implementation'}, 'entrypoint': 'reference.py'})
    verifier = JSONClient(db, {'verdict': 'accepted', 'reason': 'Independent fixed implementation review',
                             'findings': [], 'coverage': ['protocol', 'analysis', 'isolation']})
    with execution_scope(db, kind='experiment', config=config(True), budget_microusd=1000000) as execution:
        parent = job(db)
        request = {'job_id': parent, 'plan_version_id': plan['version_id'], 'mandate_version': mandate['mandate_version'],
                   'idempotency_key': 'prepare', 'reason': 'Prepare fixture without real research'}
        result = experiments.implement(request, author, reference, verifier=verifier, backend=backend, transport=transport)
        assert result['status'] == 'preparation_ready' and result['execution_authorized'] is False
        assert result['model_quote']['profiles'][0]['calls'] == 1 and result['compute_preconditions']
        assert len(author.requests) == 6 and len(sends) == 1
        assert all(r['task_kind'] != 'experiment' for r in backend.requests)
        again = experiments.implement(request, author, reference, verifier=verifier, backend=backend, transport=transport)
        assert again['id'] == result['id'] and len(author.requests) == 6 and len(sends) == 1
        assert not store.values(db.conn, 'commitments')
        assert svc.get_version(plan['version_id']) == before
        assert RuntimeService(db.conn).get_execution(execution['execution_id'])['config'] == {**config(True), 'recovery_policy': RuntimeService(db.conn).get_execution(execution['execution_id'])['config']['recovery_policy']}
        changed = config(True)
        changed['experiment']['endpoint'] = 'unix:///another-fixture.sock'
        with pytest.raises(FrameworkError) as stale:
            readiness(experiments, plan['version_id'], result['implementation_id'], job_id=parent, config=changed)
        assert stale.value.code == 'implementation_validation_stale'
        latest = store.values(db.conn, 'validations', implementation_id=result['implementation_id'])[-1]
        with store.transaction(db.conn):
            store.put(db.conn, 'validations', plan['version_id'], parent,
                {**{k: v for k, v in latest.items() if k not in {'id', 'payload_json', 'fact_kind', 'created_at'}},
                 'status': 'blocked', 'technical_review': {'verdict': 'rejected', 'reason': 'Later independent check found a mismatch'}})
        with pytest.raises(FrameworkError) as rejected:
            readiness(experiments, plan['version_id'], result['implementation_id'], job_id=parent)
        assert rejected.value.code == 'implementation_not_ready'


def test_saved_tool_response_survives_pause_before_step_receipt_without_rebuy(research, monkeypatch):
    from edara.framework.execution.context import current_context
    from edara.framework.execution.service import RuntimeControlError
    db, _, _ = research
    experiments, plan, mandate = prepare_authority(research)
    monkeypatch.setattr(ResourceService, '_public_url', staticmethod(lambda url: None))
    calls = []
    transport = httpx.MockTransport(lambda request: (calls.append(1) or httpx.Response(200, content=b'original fixture')))
    def choose(packet):
        if not packet['history']:
            return {'action': 'fetch_file', 'reason': 'Read fixed source',
                    'parameters': {'url': 'https://fixture.invalid/data', 'purpose': 'Read source before resource choice'}}
        assert packet['history'][0]['outcome']['resource_id']
        return {'action': 'needs_resources', 'reason': 'Choose whether to supply a compute environment',
                'requirements': [{'need_id': 'compute', 'kind': 'compute', 'reason': 'A compute environment is required',
                                  'require_verified': True}]}
    author = JSONClient(db, choose)
    original = store.put
    paused = []
    def put(conn, name, *args, **kwargs):
        if name == 'preparation_steps' and not paused:
            paused.append(True)
            active = current_context(conn)
            RuntimeService(conn).control(active['execution_id'], 'pause', expected_control_revision=0, idempotency_key='fixture-pause')
            # Raise outside the publication transaction so its actual pause survives.
            raise RuntimeControlError('runtime_paused', 'Fixture paused before preparation publication')
        return original(conn, name, *args, **kwargs)
    monkeypatch.setattr(store, 'put', put)
    with pytest.raises(RuntimeControlError):
        with execution_scope(db, kind='experiment', config=config(), budget_microusd=100000) as execution:
            parent = job(db)
            request = {'job_id': parent, 'plan_version_id': plan['version_id'], 'mandate_version': mandate['mandate_version'],
                       'idempotency_key': 'interrupted', 'reason': 'Recover original preparation'}
            experiments.implement(request, author, transport=transport)
    # RuntimeControlError acknowledges pause on scope exit even if publication rolled back.
    current = RuntimeService(db.conn).get_execution(execution['execution_id'])
    RuntimeService(db.conn).control(execution['execution_id'], 'resume', expected_control_revision=current['control_revision'], idempotency_key='fixture-resume')
    with execution_scope(db, kind='experiment', execution_id=execution['execution_id']):
        result = experiments.implement(request, author, transport=transport)
        assert result['status'] == 'needs_resources' and len(author.requests) == 2 and len(calls) == 1
        assert db.fetchone('SELECT execution_id FROM jobs WHERE job_id=?', (result['task_id'],))['execution_id'] == execution['execution_id']


def test_preparation_tool_projection_keeps_read_pages_and_dependency_results():
    value = {'entries': [{'title': 'dataset'}], 'source_resource_id': 'resource', 'text': 'README contents',
             'files': [{'archive_path': 'pyproject.toml'}], 'next_offset': 20,
             'requirements': ['a==1'], 'packages': [{'name': 'a'}], 'output': {'target_tags': ['py3-none-any']}}
    assert PreparationCoordinator._summary(value) == value
    assert 'text' not in PreparationCoordinator._summary(value, recent=False)


def test_policy_preparation_waits_in_original_delegation_without_audit(research):
    from tests.framework.test_policy_research_loop import ObservingPolicy, decision_for, run_policy
    db, _, _ = research
    experiments, plan, mandate = prepare_authority(research)
    author = JSONClient(db, {'action': 'needs_resources', 'reason': 'Select whether to provide a missing model',
        'requirements': [{'need_id': 'model', 'kind': 'model', 'reason': 'A subject model is required'}]})
    policy_model = ObservingPolicy(lambda observation: decision_for(observation, 'implement_experiment', target=plan['version_id']))
    result, dispatcher = run_policy(db, policy_model, steps=1, policy_config=config() | {'policy_protocol': 'research/offers-v2'},
        experiment_clients={'implementation': author, 'reference_analyst': author, 'implementation_verifier': author})
    assert result['status'] == 'needs_resources'
    step = db.fetchone('SELECT * FROM policy_steps ORDER BY rowid DESC LIMIT 1')
    assert step['status'] == 'resource_waiting' and not step['audit_job_id']
    assert db.fetchone('SELECT status FROM jobs WHERE job_id=?', (step['action_job_id'],))['status'] == 'waiting'
    assert len(policy_model.selections) == 0 and len(author.requests) == 1 and not policy_model.audited
    assert step['decision_job_id'] is None and step['audit_job_id'] is None
    from edara.framework.policy.author_review import verified_preparation_route
    assert verified_preparation_route(db.conn,dict(step),json.loads(step['decision_json']))


def test_resource_supply_probe_verifies_before_continuing_without_a_new_decision(research, monkeypatch):
    from edara.framework.experiments.bindings import ResourceBindingService
    from edara.framework.experiments.backend import validate_experiment_config
    db, _, _ = research
    experiments, plan, mandate = prepare_authority(research)
    def choose(packet):
        if not packet['history']:
            return {'action': 'needs_resources', 'reason': 'Provide a verified compute allocation',
                'requirements': [{'need_id': 'gpu', 'kind': 'compute', 'minimum': {'gpu_count': 1},
                                   'require_verified': True, 'reason': 'The plan needs GPU capacity'}]}
        assert any(e['kind'] == 'compute' and e['verification'] == 'verified' for e in packet['resource_inventory']['entries'])
        return {'action': 'needs_resources', 'reason': 'Choose the next independent missing material',
            'requirements': [{'need_id': 'data', 'kind': 'material', 'reason': 'A dataset is required'}]}
    author = JSONClient(db, choose)
    initial = config(); initial.pop('experiment')
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='experiment', config=initial, budget_microusd=100000) as execution:
        parent = job(db)
        request = {'job_id': parent, 'plan_version_id': plan['version_id'], 'mandate_version': mandate['mandate_version'],
                   'idempotency_key': 'waiting-gpu', 'reason': 'Prepare under bounded resources'}
        waiting = experiments.implement(request, author)
        runtime.finish(execution['execution_id'], 'waiting', result=waiting)
    compute = validate_experiment_config(config()['experiment'] | {'gpu_devices': ['GPU-fixture']})
    with execution_scope(db, kind='research_response', source='human', config={'mode': 'local'}) as command:
        supplied = ResourceBindingService(db.conn).apply(execution['execution_id'], job_id=command['execution_id'],
            request_id=waiting['request_id'], expected_revision=0, expected_control_revision=0,
            resources={'experiment': compute}, idempotency_key='supply-gpu')
    assert supplied['status'] == 'needs_validation' and not supplied['can_continue']
    assert not db.fetchone('SELECT 1 FROM policy_science_responses WHERE request_id=?', (waiting['request_id'],))
    backend = ReceiptBackend(db.conn)
    probes = []
    def probe(job_id):
        probes.append(job_id)
        return backend.record(job_id, 'environment_probe', {'backend_config_sha256': store.digest(compute)},
            {'status': 'succeeded', 'capabilities': {'gpu_count': 1, 'cpus': 1, 'memory_bytes': 536870912}})
    backend.probe_resources = probe
    runtime.control(execution['execution_id'], 'resume', expected_control_revision=0, idempotency_key='resume-supply')
    with execution_scope(db, kind='experiment', execution_id=execution['execution_id']):
        next_wait = experiments.implement(request, author, backend=backend)
        assert next_wait['status'] == 'needs_resources' and next_wait['request_id'] != waiting['request_id']
        answer = json.loads(db.fetchone('SELECT data_json FROM policy_science_responses WHERE request_id=?', (waiting['request_id'],))['data_json'])
        assert answer['answer']['resolution'] == 'resources_provided' and answer['answer']['verified_match']['satisfied']
        assert len(probes) == 1 and len(author.requests) == 2


def test_binary_executor_resource_keeps_bytes_and_never_enters_subject_projection(research, tmp_path):
    import base64
    import hashlib
    from edara.framework.experiments.preparation import resource_inputs
    db, _, _ = research
    experiments, plan, _ = prepare_authority(research)
    raw = b'\xff\x00\x80binary-source'
    source = tmp_path / 'data.bin'; source.write_bytes(raw)
    checksum = hashlib.sha256(raw).hexdigest()
    grant = {'kind': 'local', 'path': str(source), 'sha256': checksum, 'visibility': ['executor'], 'max_bytes': 4096}
    with execution_scope(db, kind='prepare', config=config() | {'resource_grants': [grant]}, budget_microusd=0):
        saved = ResourceService(db.conn, experiments.root).import_local(job(db), path=str(source), expected_sha256=checksum, max_bytes=4096)
        bundle = {'implementation': {'resource_inputs': [{'resource_id': saved['resource_id'], 'content_hash': checksum, 'consumer': 'executor'}]}}
        output = resource_inputs(experiments, plan, bundle, 'executor')[saved['resource_id']]
        assert output['encoding'] == 'base64' and base64.b64decode(output['data']) == raw
        assert resource_inputs(experiments, plan, bundle, 'subject') == {}
