import hashlib
import json
from pathlib import Path
from copy import deepcopy
import pytest

import control_fixture as c
import evidence_fixture as e
import native_proposal_fixture as n
import proposal_fixture as p

from edara.agent.contracts import canonical_json_bytes
from edara.agent.experiment_cycle import (
    CODEX_MODEL, CODEX_REASONING_EFFORT, IMPLEMENTATION_SCHEMA,
    LocalExperimentRunner, validate_implementation,
)
from edara.agent.experiment_resources import HTTPSResourceFetcher
from edara.agent.experiment_skills import ExperimentCapabilityPack
from edara.agent.exploration_basis import NativeExplorationBindSkill, build_exploration_basis
from edara.agent.model_transport import NativeResearchJSONModel
from edara.agent.native_policy import NativePolicyModel
from edara.agent.native_proposal_state import proposal_review_history
from edara.agent.proposal_model_ports import ProposalModelProposer, ProposalModelReviewer, ExperimentModelReviewer
from edara.agent.proposal_skills import ProposalDesignCapabilityPack, ExperimentResourceCapabilityPack
from edara.agent.runtime import create_run
from edara.agent.runtime_config import template
from edara.agent.runtime_export import export_payload
from edara.agent.skill import SkillRegistry
from edara.agent.store_v2 import StateRef


class FakeCodex:
    def implement(self, *, work_directory, bundle, python_executable, source_state_ref):
        root = Path(work_directory)
        root.mkdir(parents=True)
        script = root / "experiment.py"
        script.write_text(
            "import json\n"
            "json.dump({'measurements':[{'metric':'mean absolute error','value':0.5,'unit':'absolute error'}]},"
            "open('metrics.json','w',encoding='utf-8'))\n",
            encoding="utf-8",
        )
        raw = script.read_bytes()
        body = {
            "schema_version": IMPLEMENTATION_SCHEMA,
            "source_state_ref": StateRef.parse(source_state_ref).as_dict(),
            "execution_card_sha256": bundle["execution_card_sha256"],
            "experiment_plan_sha256": bundle["experiment_plan_sha256"],
            "method_sha256": bundle["method_sha256"],
            "resource_preparation_sha256": bundle["resource_preparation_sha256"],
            "codex": {"model": CODEX_MODEL, "reasoning_effort": CODEX_REASONING_EFFORT,
                      "session_id": "offline-codex", "usage": None},
            "work_directory": str(root.resolve()),
            "command": [str(Path(python_executable).resolve()), str(script.resolve())],
            "metrics_path": "metrics.json",
            "files": [{"path": "experiment.py", "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}],
            "correspondence": [{"step_id": item["step_id"], "paths": ["experiment.py"],
                                "description": "Offline implementation of the reviewed step."}
                               for item in bundle["execution_card"]["procedures"]],
            "checks": ["offline syntax fixture"], "status": "ready_for_review",
            "summary": "Offline implementation fixture.", "created_at": c.NOW,
        }
        body["implementation_id"] = "experiment-implementation-" + hashlib.sha256(canonical_json_bytes(body)).hexdigest()
        return validate_implementation(body)


class RepairingProposer(p.FakeProposer):
    def __init__(self):
        super().__init__()
        self.method_calls = 0
        self.experiment_calls = 0

    def design_method(self, **kwargs):
        self.method_calls += 1
        if self.method_calls == 1:
            return "method response must be an object", self._receipt("design_method"), dict(self.usage)
        return super().design_method(**kwargs)

    def design_experiment(self, **kwargs):
        self.experiment_calls += 1
        payload, receipt, usage = super().design_experiment(**kwargs)
        if self.experiment_calls == 1:
            payload["assets"][0]["role"] = "unsupported-role"
        return payload, receipt, usage

    def revise_hypothesis(self, **kwargs):
        payload, receipt, usage = super().revise_hypothesis(**kwargs)
        payload["observable_prediction"] = (
            "On the declared synthetic development tensors, mean absolute error is lower "
            "than the unchanged baseline under equal operations."
        )
        return payload, receipt, usage


class LinkedRevisionProposer(p.FakeProposer):
    def design_experiment(self, **kwargs):
        payload, receipt, usage = super().design_experiment(**kwargs)
        payload['assets'].append(dict(asset_id='cpython', role='dependency', origin='local',
            identity='CPython', version='3.13.5', locator=None, expected_sha256=None, required=True))
        return payload, receipt, usage

    def revise_hypothesis(self, **kwargs):
        payload, receipt, usage = super().revise_hypothesis(**kwargs)
        payload['mechanism'] = 'A local synthetic residual correction, with no deployed-quality inference.'
        payload['unknowns'] = ['Whether the synthetic mechanism transfers to actual diffusion models.']
        return payload, receipt, usage

    def revise_linked_design(self, *, candidate, method, experiment, issues, strategy):
        from edara.agent.proposal_skills import _HYPOTHESIS_MODEL_FIELDS, _METHOD_MODEL_FIELDS, _EXPERIMENT_MODEL_FIELDS
        bodies = {name: {key: deepcopy(value[key]) for key in fields}
                  for name, value, fields in (
                      ('hypothesis', candidate, _HYPOTHESIS_MODEL_FIELDS),
                      ('method', method, _METHOD_MODEL_FIELDS),
                      ('experiment', experiment, _EXPERIMENT_MODEL_FIELDS))}
        bodies['hypothesis']['scope'] = 'Only the declared synthetic development tensors; no deployed quality claim.'
        bodies['method']['excluded_complexity'].append('No extrapolation beyond the synthetic development tensors.')
        bodies['experiment']['claim'] = 'A local comparison on the declared synthetic development tensors only.'
        return dict(**bodies, responses=[{'issue_id': issue['issue_id'],
            'response': 'The hypothesis, method boundary and experiment claim now share the local scope.'}
            for issue in issues], reason='Align all three scientific artifacts with the synthetic scope.'), self._receipt('revise_linked_design'), dict(self.usage)


class CombinedReviewer(p.FakeReviewer):
    identity = e.IDENTITY

    def __init__(self, *, require_linked_revision=False):
        super().__init__()
        self.require_linked_revision = require_linked_revision
        self.hypothesis_review_count = 0
        self.implementation_review_count = 0

    def review_design(self, **kwargs):
        if self.require_linked_revision and self.design_calls == 0:
            self.design_calls += 1
            return [{'rule_id': 'method_error', 'evidence_ids': [],
                     'message': 'source-1 requires the method boundary and claim to match the synthetic experiment.'}], self._receipt('review_design'), dict(self.usage)
        return super().review_design(**kwargs)

    def review_hypothesis(self, **_kwargs):
        self.hypothesis_review_count += 1
        if self.hypothesis_review_count == 1:
            return {"verdict": "rejected", "issues": [{
                "rule_id": "hypothesis_overclaim",
                "evidence_ids": [],
                "message": "source-1 supports a local mechanism check, not a class-wide quality claim.",
            }]}, self._receipt("review_hypothesis"), dict(self.usage)
        return super().review_hypothesis(**_kwargs)

    def review_experiment_implementation(self, **_kwargs):
        self.implementation_review_count += 1
        if self.implementation_review_count == 1:
            return {"verdict": "revision_required", "issues": [{
                "code": "output_file_cleanup",
                "message": "Remove debug outputs before the formal run.",
                "scientific_change": False,
                "paths": ["experiment.py"],
            }]}, None, p.USAGE
        return {"verdict": "accepted", "issues": []}, None, p.USAGE

    def review_experiment_result(self, **_kwargs):
        return {"verdict": "supports", "findings": ["The recorded development metric is complete."],
                "limitations": ["This is one exploratory synthetic run."]}, None, p.USAGE


@pytest.mark.parametrize('joint_review,resources_present,optional_hypothesis_review', [
    (False, True, False), (True, True, False), (True, False, False), (True, True, True)])
def test_exploratory_materials_reach_one_reviewed_feedback_round(tmp_path, joint_review, resources_present, optional_hypothesis_review):
    topic = tmp_path / "topic.md"
    topic.write_text("# Quantized diffusion correction\nExplore a minimal correction experiment.", encoding="utf-8")
    topic_hash = hashlib.sha256(topic.read_bytes()).hexdigest()
    material_content = {
        "schema_version": "edara.technical-atom/v5", "atom_role": "core_mechanism",
        "mechanism": "Accumulated inference error can be corrected at test time.",
        "source_paper": {"title": "Fixture paper", "arxiv_id": "2508.12094v4"},
    }
    basis = build_exploration_basis(source_run_id="source-run",
        source_state_ref=StateRef("source-run", 9, "a" * 64).as_dict(),
        source_code_identity="b" * 64, topic_sha256=topic_hash,
        materials=[{"material_id": "technical-atom-fixture", "kind": "technical_atom",
            "artifact_sha256": "c" * 64, "review_sha256": "d" * 64,
            "scientific_status": "accepted", "title": "Fixture paper",
            "summary": material_content["mechanism"], "source_quote": material_content["mechanism"],
            "source_locator": "https://arxiv.org/abs/2508.12094v4", "content": material_content}],
        created_at=c.NOW)
    basis_path = tmp_path / "basis.json"
    basis_path.write_text(json.dumps(basis), encoding="utf-8")
    dataset = tmp_path / "dataset.json"
    dataset.write_text("{}", encoding="utf-8")
    config = template("exploratory-experiment", joint_review=joint_review)
    config["research"]["constraints"] = ["z constraint", "a constraint"]
    config["network"]["mode"] = "offline"
    config["memory"]["mode"] = "lexical_baseline"
    config["experiment"].update(python_executable=str(Path(__file__).parents[1] / ".venv" / "Scripts" / "python.exe"),
                                resource_root=str(tmp_path / "resources"),
                                local_catalog={"fixture-dataset": str(dataset)} if resources_present else {})
    for role, identity in (("policy", c.POLICY_IDENTITY), ("proposer", p.PROPOSER_IDENTITY),
                           ("scientific_reviewer", e.IDENTITY)):
        config["roles"][role]["identity"] = dict(identity)
        config["roles"][role]["base_url"] = "https://offline.invalid/v1"

    resource_feedback = []
    linked_repairs = []
    if joint_review:
        config['exploration']['resource_summary'] = dict(schema_version='edara.execution-resource-summary/v1',
            probe_sha256='f'*64, experiment_container={'python':'3.13.5', 'numpy':'2.1.3'})
        config['exploration']['container'] = dict(executable='docker', context='offline-docker',
            image='sha256:'+'a'*64, cpus=1, memory_bytes=1024**3, pids_limit=64)

    def ports(store, workspace, frozen, context):
        policy_transport = c.PolicyTransport(store)
        feedback_rounds = []
        def choose_feedback(view, selected):
            if resource_feedback and not resources_present:
                return next(a for a in view['legal_actions'] if a['action_type']=='pause')
            if optional_hypothesis_review:
                for capability in ('proposal.hypothesis.revise', 'proposal.hypothesis.review'):
                    action = next((item for item in view['legal_actions']
                                   if item['capability_id'] == capability), None)
                    if action is not None:
                        return action
            if joint_review and not optional_hypothesis_review:
                method = next((item for item in view['legal_actions']
                               if item['capability_id'] == 'proposal.method.design'), None)
                if method is not None:
                    return method
            feedback = [item for item in view["legal_actions"]
                        if item["capability_id"].startswith("experiment.feedback.")]
            if not feedback:
                return selected
            capability = ("experiment.feedback.revise" if not feedback_rounds
                          else "experiment.feedback.stop")
            feedback_rounds.append(capability)
            return next(item for item in feedback if item["capability_id"] == capability)
        policy_transport.choose_action = choose_feedback
        if joint_review:
            def explicit_feedback(view, selected, decision):
                if not selected['capability_id'].startswith('experiment.feedback.'):
                    return decision
                stop = selected['capability_id']=='experiment.feedback.stop'
                return dict(schema_version='edara.agent-research-action/v1',selection=decision,
                    action_parameters=dict(reason='The synthetic outcome warrants '+('stopping at the stated boundary.' if stop else 'one concrete comparison change.'),
                        target_problem='Interpretation remains limited to the synthetic test.',
                        next_objective=None if stop else 'Inspect a revised comparison under the same measurement definition.',
                        parameters={'scope':'synthetic comparison only'},finding_indices=[0]))
            policy_transport.decision_transform = explicit_feedback
        policy = NativePolicyModel(policy_transport, context_factory=context,
                                   parameters=frozen["roles"]["policy"]["parameters"])
        class ObservingProposer(LinkedRevisionProposer):
            def design_experiment(self, **kwargs):
                feedback = kwargs.get('feedback')
                if feedback and feedback.get('source') == 'resource_preparation':
                    resource_feedback.append(deepcopy(feedback))
                return super().design_experiment(**kwargs)
        class RepairingLinkedTransport(n.ProposalTransport):
            def response(self, prompt_text):
                head = json.loads(prompt_text.split('\n<output_correction>', 1)[0])
                if head['operation'] != 'revise_linked_design':
                    return super().response(prompt_text)
                if '\n<output_correction>\n' in prompt_text:
                    correction = json.loads(prompt_text.split('\n<output_correction>\n')[1].split('\n</output_correction>')[0])
                    candidate = correction['previous_output']
                    assert candidate['method']['formalism'] == ['invalid field type']
                    assert head['inputs']['method']['scientific_body_from'] == 'output_correction.previous_output.method'
                    candidate['method']['formalism'] = 'Explicit algorithm step. ' * 200 + 'End.'
                    linked_repairs.append(prompt_text)
                    return candidate
                value = super().response(prompt_text)
                if not linked_repairs:
                    value['method']['formalism'] = ['invalid field type']
                return value
        transport_type = RepairingLinkedTransport if joint_review and resources_present and not optional_hypothesis_review else n.ProposalTransport
        proposer_transport = transport_type(store, ObservingProposer() if joint_review else RepairingProposer())
        reviewer_transport = n.ProposalTransport(store, CombinedReviewer(require_linked_revision=joint_review and resources_present))
        proposer_model = NativeResearchJSONModel(proposer_transport, role="proposer", context_factory=context,
                                                  parameters=frozen["roles"]["proposer"]["parameters"])
        reviewer_model = NativeResearchJSONModel(reviewer_transport, role="scientific_reviewer", context_factory=context,
                                                  parameters=frozen["roles"]["scientific_reviewer"]["parameters"])
        summary = frozen.get('exploration', {}).get('resource_summary')
        proposer = ProposalModelProposer(proposer_model, p.PROPOSER_IDENTITY, resource_summary=summary)
        reviewer = ProposalModelReviewer(reviewer_model, e.IDENTITY,
            review_history=lambda: proposal_review_history(store.view(), reviewer_model._operation_prefix), resource_summary=summary)
        experiment_reviewer = ExperimentModelReviewer(reviewer_model, e.IDENTITY)
        coding_adapter = FakeCodex()
        experiment_runner = LocalExperimentRunner(python_executable=Path(frozen['experiment']['python_executable']))
        if joint_review:
            from isolated_experiment_fixture import Coding, Containers
            from edara.agent.container_execution import DockerExperimentExecutor
            from edara.agent.isolated_experiment import IsolatedCodingAdapter, IsolatedExperimentRunner
            executor = DockerExperimentExecutor(executable=Path('docker'),context='offline-docker',image='sha256:'+'a'*64,
                cpus=1,memory_bytes=1024**3,pids_limit=64,timeout_seconds=20,
                run_command=Containers(metric='mean absolute error'))
            coding_adapter = IsolatedCodingAdapter(coder=Coding(),executor=executor,
                environment=summary,max_rounds=3,workspace=workspace)
            experiment_runner = IsolatedExperimentRunner(executor)
        from edara.agent.experiment_resources import environment_binding
        binding = environment_binding(summary, (frozen.get('exploration', {}).get('container') or {}).get('image'))
        skills = [NativeExplorationBindSkill(workspace),
                  *ProposalDesignCapabilityPack(workspace, proposer, reviewer, joint_review=joint_review).skills(),
                  *ExperimentResourceCapabilityPack(workspace, Path(frozen["experiment"]["resource_root"]),
                    {key: Path(value) for key, value in frozen["experiment"]["local_catalog"].items()}, None, environment=binding).skills(),
                  *ExperimentCapabilityPack(workspace, codex_adapter=coding_adapter,
                    work_root=store.run_dir / "experiments",
                    python_executable=Path(frozen["experiment"]["python_executable"]),
                    runner=experiment_runner,isolated=joint_review,
                    reviewer=experiment_reviewer).skills()]
        return SkillRegistry(skills), policy, (proposer_model, reviewer_model), None

    with create_run(tmp_path / "run", topic_path=topic, config=config,
                    target="exploratory-experiment", basis_path=basis_path, ports_builder=ports) as task:
        result = task.loop.run(clock=lambda: c.NOW, policy_model=task.policy)
        if not resources_present:
            assert result["status"] == "paused", result
            view = task.store.view()
            assert view.get("run_control", "current")["completion_ref"] is None
            records = [view.read_object(ref) for _, ref in view.references("research_artifacts")
                       if ref.object_schema.startswith("edara.experiment-resource-preparation/")]
            assert records and records[-1]["status"] == "resources_pending"
            assert len(resource_feedback) == 1
            assert resource_feedback[0]['resource_preparation'] in records
            assert result['reason_code'] != 'no_legal_action'
            assert task.store.verify()['verdict']=='passed'
            assert any(item["status"] == "needs_user" for item in records[-1]["items"])
            from edara.agent.execution_state import read_skill_executions
            assert not any(item["skill_invocation"]["capability_id"] == "experiment.code.generate"
                           for item in read_skill_executions(view))
            assert not any(view.read_object(ref)["selected_action"]["action_type"] == "propose_finish"
                           for _, ref in view.references("turn_decisions"))
            return
        assert result["status"] == "completed", result
        if joint_review and resources_present and not optional_hypothesis_review:
            assert len(linked_repairs) == 1
            task.store.verify()
        control = task.store.view().get("run_control", "current")
        completion = task.store.read_object(task.store.object_ref(control["completion_ref"]["sha256"]))
        assert completion["verdict"] == "feedback_round_completed"
        exported = export_payload(task.store)
        assert any(item["stage"] == "stage-4" for item in exported["materials"])
        assert "do not establish a general scientific claim" in exported["scientific_boundary"]
        from edara.agent.execution_state import read_skill_executions
        if joint_review:
            executions = read_skill_executions(task.store.view())
            assert any(item['skill_invocation']['capability_id'] == 'proposal.design.revise'
                       and item['skill_result']['status'] == 'completed' for item in executions)
            for item in executions:
                invocation = item['skill_invocation']
                if invocation['capability_id'] in {'experiment.code.generate', 'experiment.implementation.review'}:
                    inputs = invocation['inputs']
                    card = task.store.view().read_object(task.store.view().reference('research_artifacts', inputs['execution_card_sha256']))
                    assert inputs['method_sha256'] == card['method_sha256']
                    assert inputs['experiment_plan_sha256'] == card['experiment_plan_sha256']
            assert any(item['skill_invocation']['capability_id'] == 'proposal.hypothesis.review'
                       for item in executions) == optional_hypothesis_review
            if optional_hypothesis_review:
                assert any(item['skill_invocation']['capability_id'] == 'proposal.hypothesis.revise'
                           and item['skill_result']['status'] == 'completed' for item in executions)
            package_refs = [ref for _, ref in task.store.view().references('research_artifacts')
                            if ref.object_schema == 'edara.agent-proposal-package/v2']
            assert package_refs
            assert all('hypothesis_review_sha256' not in task.store.read_object(ref) for ref in package_refs)
            deliveries = list((task.store.run_dir/'reports').glob('x4-a-*/experiments/*/experiment.json'))
            assert len(deliveries)==2
            for path in deliveries:
                delivery = json.loads(path.read_text(encoding='utf-8'))
                assert delivery['x4_a']=='passed'
                assert delivery['scientific_interpretation']=='pending'
                assert delivery['feedback_observation']=='pending'
                assert (path.parent/'outputs/raw.csv').is_file()
                assert (path.parent/'source/experiment.py').is_file()
        decisions = [task.store.read_object(task.store.object_ref(
                         item["skill_result"]["outputs"]["feedback_decision_sha256"]))
                     for item in read_skill_executions(task.store.view())
                     if item["skill_invocation"]["capability_id"].startswith("experiment.feedback.")]
        assert [item["action"] for item in decisions] == ["revise_proposal", "stop"]
        if joint_review:
            assert all(d['schema_version']=='edara.experiment-feedback-decision/v3' for d in decisions)
            assert all(d['reason'].startswith('The synthetic outcome warrants ') for d in decisions)
