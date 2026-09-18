"""Evidence reduction through the real loop and same-source runtime recovery."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import runtime_fixture as f
from edara.agent import runtime
from edara.agent.call_journal import ModelCallJournal
from edara.agent.model_transport import NativeResearchJSONModel
from edara.agent.research_evidence_skills import EVIDENCE_STATEMENT_CAPABILITY
from edara.agent.research_model_ports import DeepSeekEvidenceProposer
from edara.agent.research_history import history_report, explain_report, diff_report
from edara.agent.store_v2 import ObjectRef
from edara.agent.execution_state import read_skill_executions
from test_agent_output_feedback import Transport


def statement_response(prompt):
    chunks = json.loads(prompt.split(' Chunks: ', 1)[1])
    return json.dumps({'statements': [dict(
        source_index=chunk['source_index'],
        statement='The source reports iterative correction and its bounded stability conditions.',
        qualifiers=['need: extension_transfer', 'bounded', 'need: extension_transfer', 'Bounded'],
    ) for chunk in chunks]})


def evidence_ports(store, workspace, config, context, *, interrupt=False, responses=()):
    registry, policy, models, network = f.build_ports(store, workspace, config, context)
    transport = Transport(store, config['roles']['proposer']['identity'], responses)
    transport.interrupt = interrupt
    model = NativeResearchJSONModel(transport, role='proposer', context_factory=context,
                                   parameters=config['roles']['proposer']['parameters'])
    registry.resolve(EVIDENCE_STATEMENT_CAPABILITY).proposer = DeepSeekEvidenceProposer(model)
    return registry, policy, (*models, model), network


def resume_saved_evidence(root):
    # An empty response iterator makes any resend of the evidence request fail.
    with runtime.resume_run(Path(root), ports_builder=evidence_ports) as task:
        model = task.loop.model_ports[-1]
        saved = [task.store.view().get('model_calls', key)
                 for key, _ in task.store.view().references('model_calls')
                 if task.store.view().get('model_calls', key)['phase'] == 'received']
        assert len(saved) == 1
        call_id = saved[0]['call_id']
        before = task.store.view().state_ref
        status = task.loop.run(clock=runtime.now, policy_model=task.policy)
        call = ModelCallJournal(task.store).record(call_id)
        assert model.transport.sends == 0
        assert call['response_ref'] == saved[0]['response_ref']
        assert call['usage'] == saved[0]['usage'] and call['phase'] == 'committed'
        executions = [row for row in read_skill_executions(task.store.view())
                      if row['skill_spec']['capability_id'] == EVIDENCE_STATEMENT_CAPABILITY]
        assert len(executions) == 1
        assert executions[0]['skill_result']['usage']['model_calls'] == 1
        assert not task.store.view().references('output_feedback')
        assert diff_report(task.store, before, task.store.head())['changes']
        return {'status': status['status'], 'sends': model.transport.sends,
                'audit': task.store.verify()['verdict']}


def test_received_evidence_recovers_without_indexes_or_resend(tmp_path):
    topic = tmp_path / 'topic.md'
    topic.write_text('Study bounded iterative correction and failure conditions.', encoding='utf-8')
    root = tmp_path / 'run'
    config = f.configuration('proposal-prefix')

    def initial_ports(*args):
        return evidence_ports(*args, interrupt=True, responses=[statement_response])

    with runtime.create_run(root, topic_path=topic, config=config, target='proposal-prefix',
                            ports_builder=initial_ports) as task:
        with pytest.raises(InterruptedError, match='response saved'):
            task.loop.run(clock=runtime.now, policy_model=task.policy)
        task.loop.pause(created_at=runtime.now(), reason_code='user_paused')
        frozen = task.store.head()
        history = history_report(task.store, frozen)
        calls = [task.store.view().get('model_calls', key)
                 for key, _ in task.store.view().references('model_calls')]
        received = next(call for call in calls if call['phase'] == 'received')
        response_ref = ObjectRef.parse(received['response_ref'])
        original = task.store.read_blob(response_ref)
        request_report = explain_report(task.store, received['request_ref']['sha256'], frozen)
        assert task.loop.model_ports[-1].transport.sends == 1

    indexes = root / 'control' / 'agent' / 'v2' / 'indexes'
    derived = list(indexes.glob('*'))
    assert derived and all(path.is_file() for path in derived)
    for path in derived:
        path.unlink()
    with runtime.open_store(root) as store:
        assert store.verify()['verdict'] == 'passed'
        assert history_report(store, frozen) == history
        assert explain_report(store, received['request_ref']['sha256'], frozen) == request_report
        assert store.read_blob(response_ref) == original
        assert store.head() == frozen

    script = ('import sys,json;sys.path.insert(0,sys.argv[1]);'
              'from test_evidence_output_recovery import resume_saved_evidence;'
              'print(json.dumps(resume_saved_evidence(sys.argv[2])))')
    process = subprocess.run([sys.executable, '-c', script, str(Path(__file__).parent), str(root)],
                             capture_output=True, text=True, timeout=180)
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == {'status': 'completed', 'sends': 0, 'audit': 'passed'}
    with runtime.open_store(root) as store:
        assert history_report(store, frozen) == history
        assert store.read_blob(response_ref) == original
        statements = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
                      if ref.object_schema == 'edara.evidence-statement/v1']
        assert statements
        assert all(row['qualifiers'] == ['Bounded', 'bounded', 'need: extension_transfer']
                   for row in statements)
        assert store.verify()['verdict'] == 'passed'
