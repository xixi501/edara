"""Registered Skills for local experiment implementation and one feedback round."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping, Protocol, Sequence

from edara.errors import ArtifactValidationError
from .experiment_cycle import (
    CODEX_MODEL, CODEX_REASONING_EFFORT, CodexCLIAdapter, LocalExperimentRunner,
    build_experiment_result, validate_experiment_result, validate_feedback_decision,
    validate_implementation, validate_implementation_review, validate_result_review,
    IMPLEMENTATION_SCHEMA, IMPLEMENTATION_REVIEW_SCHEMA, EXPERIMENT_RESULT_SCHEMA,
    RESULT_REVIEW_SCHEMA, FEEDBACK_DECISION_SCHEMA,
    EXPERIMENT_EVIDENCE_REQUEST_SCHEMA, validate_experiment_evidence_request,
)
from .experiment_resources import RESOURCE_PREPARATION_SCHEMA, validate_resource_preparation
from .proposal_contracts import validate_complete_execution_card, validate_complete_experiment_plan, validate_method_design
from .proposal_skills import _ProposalSkill, _digest
from .research_contracts import validate_research_model_call
from .skill_contracts import build_skill_spec
from .store_v2 import ObjectRef, StateRef, StateStoreError


CODE_GENERATE_CAPABILITY = "experiment.code.generate"
IMPLEMENTATION_REVIEW_CAPABILITY = "experiment.implementation.review"
EXPERIMENT_RUN_CAPABILITY = "experiment.run.local"
RESULT_REVIEW_CAPABILITY = "experiment.result.review"
EVIDENCE_REQUEST_CAPABILITY = "experiment.evidence.request"
FEEDBACK_ACTIONS = {
    "experiment.feedback.repair": "repair",
    "experiment.feedback.revise": "revise_proposal",
    "experiment.feedback.supplement": "supplement_evidence",
    "experiment.feedback.expand": "expand_experiment",
    "experiment.feedback.stop": "stop",
}


class ExperimentReviewerPort(Protocol):
    identity: Mapping[str, object]

    def review_implementation(self, *, execution_card, experiment_plan, method, implementation, source_files): ...
    def review_result(self, *, execution_card, result, stdout, stderr): ...


def _source_files(implementation: Mapping[str, object]) -> list[dict[str, str]]:
    value = validate_implementation(implementation)
    root = Path(value["work_directory"]).resolve()
    result = []
    total = 0
    for row in value["files"]:
        path = (root / row["path"]).resolve()
        if root not in path.parents or not path.is_file():
            raise ArtifactValidationError("Implementation source file is unavailable.")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["sha256"] or len(raw) != row["size_bytes"]:
            raise ArtifactValidationError("Implementation source differs from its recorded manifest.")
        total += len(raw)
        if total > 1_000_000:
            raise ArtifactValidationError("Implementation review source exceeds its configured input bound.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        result.append({"path": row["path"], "sha256": row["sha256"], "content": text})
    if not result:
        raise ArtifactValidationError("Implementation review lacks readable source code.")
    return result


class ExperimentCodeGenerateSkill(_ProposalSkill):
    def __init__(self, workspace, adapter: CodexCLIAdapter, *, work_root: Path, python_executable: Path, isolated=False, grouped=False, repairable=False, separated=False):
        super().__init__(workspace)
        self.adapter, self.work_root, self.python_executable = adapter, Path(work_root), Path(python_executable)
        self.grouped = grouped
        self.repairable = repairable
        self.separated = separated
        measured_fields=('measurement_plan_sha256','measurement_review_sha256','implementation_issue_sha256') + (('previous_implementation_sha256',) if repairable else ('checker_sha256',))
        if separated:
            measured_fields=tuple('definition_review_sha256' if k=='measurement_review_sha256' else k for k in measured_fields)
        self._spec = build_skill_spec(skill_id="skill.experiment.code-generate", skill_version="v5" if separated else "v4" if repairable else "v3" if grouped else "v2" if isolated else "v1",
            capability_id=CODE_GENERATE_CAPABILITY,
            input_schema={"execution_card_sha256":"sha256", "experiment_plan_sha256":"sha256",
                          "method_sha256":"sha256", "resource_preparation_sha256":"sha256",
                          "feedback_decision_sha256":"sha256",
                          **({k:'sha256' for k in measured_fields} if grouped else {})},
            output_schema={"implementation_sha256":"sha256", "ready_for_review":"boolean"},
            required_permissions=["external_execution","filesystem_read","filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["code_failure","environment_failure","harness_failure","resource_unavailable"],
            idempotency="content_hash", compensation_action=None)

    def execute(self, invocation):
        call = self._call(invocation)
        inputs = call["inputs"]
        card = validate_complete_execution_card(self.workspace.read_json(inputs["execution_card_sha256"]))
        plan = validate_complete_experiment_plan(self.workspace.read_json(inputs["experiment_plan_sha256"]))
        method = validate_method_design(self.workspace.read_json(inputs["method_sha256"]))
        preparation = validate_resource_preparation(self.workspace.read_json(inputs["resource_preparation_sha256"]))
        if preparation["status"] != "ready_for_coding":
            raise ArtifactValidationError("Experiment coding requires prepared resources.")
        if (card["experiment_plan_sha256"] != _digest(plan) or card["method_sha256"] != _digest(method)
                or preparation["execution_card_sha256"] != _digest(card)):
            raise ArtifactValidationError("Experiment coding bundle is cross-bound.")
        work = self.work_root / ("implementation-" + call["invocation_id"].split("-")[-1])
        bundle = {"execution_card_sha256": _digest(card), "execution_card": card,
                  "experiment_plan_sha256": _digest(plan), "experiment_plan": plan,
                  "method_sha256": _digest(method), "method": method,
                  "resource_preparation_sha256": _digest(preparation), "resource_preparation": preparation}
        if self.grouped:
            from .grouped_measurements import validate_measurement_plan, validate_measurement_review, validate_plan_card
            from .experiment_checker import validate_checker
            measured = validate_measurement_plan(self.workspace.read_json(inputs['measurement_plan_sha256']))
            review_key='definition_review_sha256' if self.separated else 'measurement_review_sha256'
            if self.separated:
                from .experiment_qualification import validate_definition_review
                checked=validate_definition_review(self.workspace.read_json(inputs[review_key]))
                if checked['resource_preparation_sha256']!=inputs['resource_preparation_sha256']:
                    raise ArtifactValidationError('Coding definition belongs to different prepared resources.')
            else:
                checked = validate_measurement_review(self.workspace.read_json(inputs[review_key]))
            validate_plan_card(measured, card)
            if checked['verdict'] != 'accepted' or checked['measurement_plan_sha256'] != _digest(measured):
                raise ArtifactValidationError('Grouped coding needs its accepted measurements.')
            if not self.repairable:
                checker = validate_checker(self.workspace.read_json(inputs['checker_sha256']))
                if (checker['measurement_review_sha256'] != _digest(checked)
                        or not all(r['comparison']['valid'] for r in checker['validation_runs'])):
                    raise ArtifactValidationError('Legacy grouped coding needs its tested independent checker.')
                bundle['checker_sha256']=inputs['checker_sha256']
            bundle.update(measurement_plan=measured, **{k:inputs[k] for k in (
                'measurement_plan_sha256',review_key)})
            captured=self.workspace.store.view().get('experiment_inputs','current')
            if (captured is not None and captured['schema_version']=='edara.reviewed-experiment-continuation/v1'
                    and inputs['measurement_plan_sha256']==captured['continuation']['measurement_plan_sha256']
                    and (self.separated or inputs['measurement_review_sha256']==captured['continuation']['measurement_review_sha256'])):
                bundle['coding_draft']=captured['continuation']['coding_draft']
            if self.repairable and inputs['previous_implementation_sha256']!='0'*64:
                from .isolated_experiment import coding_draft_input
                bundle['previous_draft']=coding_draft_input(inputs,self.workspace.read_json,
                    lambda ref:self.workspace.read_bytes(ref['sha256'],suffix='experiment'))
            if inputs['implementation_issue_sha256']!='0'*64:
                from .isolated_experiment import coding_revision_input
                bundle['implementation_correction']=coding_revision_input(
                    inputs,self.workspace.read_json,
                    lambda ref:self.workspace.read_bytes(ref['sha256'],suffix='experiment'))
        feedback_sha = str(inputs["feedback_decision_sha256"])
        if feedback_sha != "0" * 64:
            feedback = validate_feedback_decision(self.workspace.read_json(feedback_sha))
            if feedback["action"] != "repair":
                raise ArtifactValidationError("Experiment coding feedback is not an engineering repair.")
            review = validate_result_review(
                self.workspace.read_json(str(feedback["result_review_sha256"]))
            )
            result = validate_experiment_result(
                self.workspace.read_json(str(review["result_sha256"]))
            )
            from .experiment_cycle import validate_experiment_attempt
            attempt = validate_experiment_attempt(
                self.workspace.read_json(str(result["attempt_sha256"]))
            )
            from .experiment_cycle import ISOLATED_ATTEMPT_SCHEMA
            suffix = 'experiment' if attempt['schema_version']==ISOLATED_ATTEMPT_SCHEMA else 'txt'
            stdout = self.workspace.read_bytes(
                str(attempt["stdout_sha256"]), suffix=suffix
            ).decode("utf-8", errors="replace")
            stderr = self.workspace.read_bytes(
                str(attempt["stderr_sha256"]), suffix=suffix
            ).decode("utf-8", errors="replace")
            bundle.update(
                feedback_decision_sha256=feedback_sha,
                feedback_decision=feedback,
                previous_result_review=review,
                previous_result=result,
                previous_attempt=attempt,
                previous_stdout=stdout,
                previous_stderr=stderr,
            )
        implementation = self.adapter.implement(work_directory=work, bundle=bundle,
            python_executable=self.python_executable, source_state_ref=call["source_state_ref"])
        reference = self.workspace.write_json(implementation)
        saved = [r['object_ref']['sha256'] for r in implementation.get('source_artifacts',[])]
        saved += [r['object_ref']['sha256'] for turn in implementation.get('coding_rounds',[]) for r in turn['records']]
        return self._complete(call, reason="codex_experiment_implementation_recorded",
            outputs={"implementation_sha256":reference["sha256"],
                     "ready_for_review":implementation["status"] == "ready_for_review"},
            artifacts=[reference["sha256"],*saved])


class ExperimentImplementationReviewSkill(_ProposalSkill):
    def __init__(self, workspace, reviewer: ExperimentReviewerPort, *, grouped=False):
        super().__init__(workspace)
        self.reviewer = reviewer
        self.reviewer_identity = self._bind_model_port(reviewer, role="reviewer")
        self.grouped=grouped
        self._spec = build_skill_spec(skill_id="skill.experiment.implementation-review", skill_version="v3" if grouped else "v1",
            capability_id=IMPLEMENTATION_REVIEW_CAPABILITY,
            input_schema={"execution_card_sha256":"sha256", "experiment_plan_sha256":"sha256",
                          "implementation_sha256":"sha256", "method_sha256":"sha256",
                          **({k:'sha256' for k in ('checker_sha256','original_result_sha256')} if grouped else {})},
            output_schema={"implementation_review_sha256":"sha256", "accepted":"boolean"},
            required_permissions=["filesystem_read","filesystem_write","model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected","harness_failure","plan_error"],
            idempotency="content_hash", compensation_action=None)

    def execute(self, invocation):
        call = self._call(invocation)
        inputs = call["inputs"]
        card = validate_complete_execution_card(self.workspace.read_json(inputs["execution_card_sha256"]))
        plan = validate_complete_experiment_plan(self.workspace.read_json(inputs["experiment_plan_sha256"]))
        method = validate_method_design(self.workspace.read_json(inputs["method_sha256"]))
        implementation = validate_implementation(self.workspace.read_json(inputs["implementation_sha256"]))
        additions = {}
        if implementation['schema_version'] in {'edara.experiment-implementation/v3','edara.experiment-implementation/v4'}:
            from .experiment_checker import checker_sources
            checker = self.workspace.read_json(inputs['checker_sha256'])
            if (checker['measurement_plan_sha256']!=implementation['measurement_plan_sha256']
                    or not all(r['comparison']['valid'] for r in checker['validation_runs'])):
                raise ArtifactValidationError('Implementation review requires the bound and tested checker.')
            additions = dict(measurement_plan=self.workspace.read_json(implementation['measurement_plan_sha256']),
                measurement_review=self.workspace.read_json(checker['measurement_review_sha256']),
                checker=checker, checker_source_files=checker_sources(checker, self.workspace))
        from .output_feedback import validate_generated
        part_records = []
        if self.grouped:
            from .experiment_review_context import (implementation_review_inputs, implementation_review_parts,
                merge_implementation_reviews, validate_implementation_review_payload)
            full_inputs = implementation_review_inputs(call, self.workspace.read_json,
                lambda ref: self.workspace.store.read_blob(ref))
            parts = implementation_review_parts(full_inputs)
            payloads, usages = [], []
            for part in parts:
                candidate, receipt, usage = self.reviewer.review_implementation(**full_inputs, review_part=part)
                if usage.get('model_calls') == 0:
                    model = self.reviewer.model
                    store = model.transport.journal.store
                    if not any(store.read_object(ObjectRef.parse(store.read_object(r)['receipt_ref'])) == receipt
                               for r in model.reuses):
                        raise StateStoreError('Implementation review reuse lacks its original bound receipt.')
                    receipt_sha = self.workspace.write_json(self._validated_model_receipt(receipt))['sha256']
                else:
                    receipt_sha, usage = self._write_model_receipt(receipt, usage)
                candidate = validate_generated(getattr(self.reviewer, 'model', None),
                    lambda: validate_implementation_review_payload(candidate))
                part_records.append(dict(index=len(part_records), case_ids=part['review_partition']['case_ids'],
                    input_sha256=_digest(part), receipt_sha256=receipt_sha))
                payloads.append(candidate)
                usages.append(usage)
                if candidate['verdict'] != 'accepted':
                    break
            payload = merge_implementation_reviews(parts, payloads)
            normalized_usage = {key: sum(u.get(key, 0) for u in usages) for key in {k for u in usages for k in u}}
        else:
            payload, receipt, usage = self.reviewer.review_implementation(execution_card=card,
                experiment_plan=plan, method=method, implementation=implementation,
                source_files=_source_files(implementation), **additions)
            receipt_sha, normalized_usage = self._write_model_receipt(receipt, usage)
        def validate_payload():
            if not isinstance(payload, Mapping) or set(payload) != {"verdict","issues"}:
                raise ArtifactValidationError("Implementation reviewer output fields differ.")
            return payload
        payload = validate_generated(getattr(self.reviewer, "model", None), validate_payload)
        body = {"schema_version":IMPLEMENTATION_REVIEW_SCHEMA,
                "source_state_ref":StateRef.parse(call["source_state_ref"]).as_dict(),
                "implementation_sha256":_digest(implementation), "execution_card_sha256":_digest(card),
                "reviewer_identity":self.reviewer_identity, "reviewer_receipt_sha256":receipt_sha,
                "verdict":payload["verdict"], "issues":payload["issues"], "created_at":call["created_at"]}
        if self.grouped:
            body.update(schema_version='edara.experiment-implementation-review/v3', review_parts=part_records,
                checker_sha256=inputs['checker_sha256'],original_result_sha256=inputs['original_result_sha256'])
        from .skill_contracts import canonical_sha256
        review = validate_generated(getattr(self.reviewer, "model", None),
            lambda: validate_implementation_review(
                {**body,"review_id":"implementation-review-"+canonical_sha256(body)}))
        reference = self.workspace.write_json(review)
        return self._complete(call, reason="experiment_implementation_independently_reviewed",
            outputs={"implementation_review_sha256":reference["sha256"],"accepted":review["verdict"]=="accepted"},
            artifacts=[reference["sha256"],receipt_sha,*[p['receipt_sha256'] for p in part_records]], usage=normalized_usage,
            outcome="positive" if review["verdict"]=="accepted" else "negative")


class ExperimentRunSkill(_ProposalSkill):
    def __init__(self, workspace, runner: LocalExperimentRunner, *, isolated=False, grouped=False,separated=False):
        super().__init__(workspace)
        self.runner = runner
        self.grouped = grouped
        self._spec = build_skill_spec(skill_id="skill.experiment.run-local", skill_version="v4" if separated else "v3" if grouped else "v2" if isolated else "v1",
            capability_id=EXPERIMENT_RUN_CAPABILITY,
            input_schema={"execution_card_sha256":"sha256", "implementation_sha256":"sha256",
                          "implementation_review_sha256":"sha256"},
            output_schema={"experiment_attempt_sha256":"sha256", "experiment_result_sha256":"sha256",
                          "succeeded":"boolean"},
            required_permissions=["external_execution","filesystem_read","filesystem_write"],
            evidence_requirement="independent_evaluator",
            failure_classes=["code_failure","environment_failure","interrupted","resource_unavailable"],
            idempotency="not_idempotent", compensation_action=None)

    def execute(self, invocation):
        call = self._call(invocation)
        inputs = call["inputs"]
        card = validate_complete_execution_card(self.workspace.read_json(inputs["execution_card_sha256"]))
        implementation = validate_implementation(self.workspace.read_json(inputs["implementation_sha256"]))
        review = validate_implementation_review(self.workspace.read_json(inputs["implementation_review_sha256"]))
        if (review["verdict"] != "accepted" or review["implementation_sha256"] != _digest(implementation)
                or review["execution_card_sha256"] != _digest(card)):
            raise ArtifactValidationError("Formal experiment requires its accepted bound implementation review.")
        if self.grouped:
            from .isolated_experiment import validate_formal_checker
            validate_formal_checker(implementation,review,self.workspace.read_json)
        attempt, stdout, stderr = self.runner.run(implementation=implementation,
            review_sha256=_digest(review), source_state_ref=call["source_state_ref"])
        from .experiment_cycle import ISOLATED_ATTEMPT_SCHEMA
        if attempt['schema_version'] == ISOLATED_ATTEMPT_SCHEMA:
            from .isolated_experiment import collect_formal_result
            stdout_ref = self.workspace.write_bytes(stdout, suffix='experiment')
            stderr_ref = self.workspace.write_bytes(stderr, suffix='experiment')
            result, raw_refs = collect_formal_result(self.workspace,implementation=implementation,
                attempt=attempt,source_state_ref=call['source_state_ref'],card=card)
            attempt_ref, result_ref = self.workspace.write_json(attempt), self.workspace.write_json(result)
            return self._complete(call, reason='formal_isolated_experiment_recorded',
                outputs={'experiment_attempt_sha256':attempt_ref['sha256'],'experiment_result_sha256':result_ref['sha256'],
                         'succeeded':result['status']=='complete'},
                artifacts=[attempt_ref['sha256'],result_ref['sha256'],stdout_ref['sha256'],stderr_ref['sha256'],*raw_refs],
                outcome='positive' if result['status']=='complete' else 'inconclusive')
        stdout_ref = self.workspace.write_bytes(stdout or b"\n", suffix="txt")
        stderr_ref = self.workspace.write_bytes(stderr or b"\n", suffix="txt")
        root = Path(implementation["work_directory"])
        metrics_path = root / implementation["metrics_path"]
        measurements, missing = [], []
        expected = {item["metric"] for item in card["measurements"]}
        if attempt["status"] == "succeeded" and metrics_path.is_file():
            try:
                raw = json.loads(metrics_path.read_text(encoding="utf-8"))
                rows = raw["measurements"] if isinstance(raw, Mapping) else None
                if not isinstance(rows,list):
                    raise ValueError
                for item in rows:
                    if not isinstance(item,Mapping) or set(item) != {"metric","value","unit"}:
                        raise ValueError
                    measurements.append({**dict(item),"source_file":implementation["metrics_path"]})
            except (ValueError,UnicodeError,KeyError):
                missing.append("valid_metrics_json")
        elif attempt["status"] == "succeeded":
            missing.append("metrics_json")
        missing.extend(sorted(expected - {item["metric"] for item in measurements}))
        result = build_experiment_result(attempt=attempt,execution_card_sha256=_digest(card),
            source_state_ref=call["source_state_ref"],measurements=measurements,missing_artifacts=missing)
        attempt_ref, result_ref = self.workspace.write_json(attempt), self.workspace.write_json(result)
        return self._complete(call, reason="formal_local_experiment_recorded",
            outputs={"experiment_attempt_sha256":attempt_ref["sha256"],"experiment_result_sha256":result_ref["sha256"],
                     "succeeded":result["status"]=="complete"},
            artifacts=[attempt_ref["sha256"],result_ref["sha256"],stdout_ref["sha256"],stderr_ref["sha256"]],
            outcome="positive" if result["status"]=="complete" else "inconclusive")


class ExperimentResultReviewSkill(_ProposalSkill):
    def __init__(self, workspace, reviewer: ExperimentReviewerPort, *, grouped=False):
        super().__init__(workspace)
        self.reviewer = reviewer
        self.reviewer_identity = self._bind_model_port(reviewer, role="reviewer")
        self.grouped = grouped
        self._spec = build_skill_spec(skill_id="skill.experiment.result-review", skill_version="v2" if grouped else "v1",
            capability_id=RESULT_REVIEW_CAPABILITY,
            input_schema={"execution_card_sha256":"sha256","experiment_result_sha256":"sha256"},
            output_schema={"result_review_sha256":"sha256"},
            required_permissions=["filesystem_read","filesystem_write","model_calls"],
            evidence_requirement="independent_evaluator",
            failure_classes=["gate_rejected","harness_failure","plan_error"],
            idempotency="content_hash",compensation_action=None)

    def execute(self, invocation):
        call=self._call(invocation); inputs=call["inputs"]
        card=validate_complete_execution_card(self.workspace.read_json(inputs["execution_card_sha256"]))
        result=validate_experiment_result(self.workspace.read_json(inputs["experiment_result_sha256"]))
        attempt = self.workspace.read_json(result["attempt_sha256"])
        from .experiment_cycle import validate_experiment_attempt
        attempt = validate_experiment_attempt(attempt)
        from .experiment_cycle import ISOLATED_ATTEMPT_SCHEMA
        suffix = 'experiment' if attempt['schema_version']==ISOLATED_ATTEMPT_SCHEMA else 'txt'
        stdout = self.workspace.read_bytes(attempt["stdout_sha256"], suffix=suffix).decode("utf-8", errors="replace")
        stderr = self.workspace.read_bytes(attempt["stderr_sha256"], suffix=suffix).decode("utf-8", errors="replace")
        additions={}
        if result['schema_version'] in {'edara.experiment-result/v3','edara.experiment-result/v4'}:
            additions=dict(measurement_plan=self.workspace.read_json(result['measurement_plan_sha256']),
                verification=None if result['verification_sha256'] is None else self.workspace.read_json(result['verification_sha256']))
        from .output_feedback import validate_generated
        part_records = []
        if self.grouped:
            from .experiment_review_context import (result_review_inputs, result_review_parts,
                result_review_summary, validate_result_review_payload)
            full_inputs = result_review_inputs(call, self.workspace.read_json,
                lambda sha: self.workspace.read_bytes(sha, suffix='experiment'))
            parts = result_review_parts(full_inputs)
            payloads, usages = [], []
            def interpret(part):
                candidate, receipt, usage = self.reviewer.review_result(execution_card=card, result=result,
                    stdout=stdout, stderr=stderr, **additions, review_part=part)
                if usage.get('model_calls') == 0:
                    model = self.reviewer.model
                    store = model.transport.journal.store
                    if not any(store.read_object(ObjectRef.parse(store.read_object(r)['receipt_ref'])) == receipt
                               for r in model.reuses):
                        raise StateStoreError('Result review reuse lacks its original bound receipt.')
                    receipt_sha = self.workspace.write_json(self._validated_model_receipt(receipt))['sha256']
                else:
                    receipt_sha, usage = self._write_model_receipt(receipt, usage)
                candidate = validate_generated(getattr(self.reviewer, 'model', None),
                    lambda: validate_result_review_payload(candidate, execution_validity=result['execution_validity'],
                        verification_status=result.get('verification_status')))
                usages.append(usage)
                return candidate, receipt_sha
            for part in parts:
                payload, receipt_sha = interpret(part)
                payloads.append(payload)
                part_records.append(dict(index=len(part_records), input_sha256=_digest(part), receipt_sha256=receipt_sha))
            synthesis = parts[0] if len(parts) == 1 else result_review_summary(full_inputs, parts, payloads)
            if len(parts) > 1:
                payload, receipt_sha = interpret(synthesis)
            normalized_usage = {key: sum(u.get(key, 0) for u in usages) for key in {k for u in usages for k in u}}
        else:
            payload,receipt,usage=self.reviewer.review_result(execution_card=card,result=result,stdout=stdout,stderr=stderr,**additions)
            receipt_sha,normalized_usage=self._write_model_receipt(receipt,usage)
        def validate_payload():
            if not isinstance(payload,Mapping) or set(payload)!={"verdict","findings","limitations"}:
                raise ArtifactValidationError("Result reviewer output fields differ.")
            if result.get('execution_validity')=='invalid' and payload['verdict']!='execution_invalid':
                raise ArtifactValidationError('Invalid execution requires execution_invalid, not a scientific conclusion.')
            return payload
        payload = validate_generated(getattr(self.reviewer, "model", None), validate_payload)
        body={"schema_version":RESULT_REVIEW_SCHEMA,"source_state_ref":StateRef.parse(call["source_state_ref"]).as_dict(),
              "result_sha256":_digest(result),"execution_card_sha256":_digest(card),
              "reviewer_identity":self.reviewer_identity,"reviewer_receipt_sha256":receipt_sha,
              "verdict":payload["verdict"],"findings":payload["findings"],"limitations":payload["limitations"],
              "created_at":call["created_at"]}
        if self.grouped:
            body.update(schema_version='edara.experiment-result-review/v2', review_parts=part_records,
                        synthesis_input_sha256=_digest(synthesis))
        from .skill_contracts import canonical_sha256
        review=validate_generated(getattr(self.reviewer, "model", None),
            lambda: validate_result_review(
                {**body,"review_id":"experiment-result-review-"+canonical_sha256(body)}))
        reference=self.workspace.write_json(review)
        return self._complete(call,reason="experiment_result_independently_reviewed",
            outputs={"result_review_sha256":reference["sha256"]},
            artifacts=list(dict.fromkeys([reference["sha256"],receipt_sha,*[p['receipt_sha256'] for p in part_records]])),
            usage=normalized_usage,outcome="positive" if review["verdict"]=="supports" else "inconclusive")


class ExperimentFeedbackDecisionSkill(_ProposalSkill):
    def __init__(self, workspace, capability_id: str, *, isolated=False):
        super().__init__(workspace)
        if capability_id not in FEEDBACK_ACTIONS:
            raise ArtifactValidationError("Unknown experiment feedback capability.")
        self.capability_id=capability_id
        self.isolated=isolated
        self._spec=build_skill_spec(skill_id="skill."+capability_id,skill_version="v2" if isolated else "v1",capability_id=capability_id,
            input_schema={"result_review_sha256":"sha256"},
            output_schema=( {"feedback_decision_sha256":"sha256","research_cycle_sha256":"sha256"}
                            if isolated else {"feedback_decision_sha256":"sha256"}),
            required_permissions=["filesystem_read","filesystem_write"],evidence_requirement="none",
            failure_classes=["harness_failure","plan_error"],idempotency="content_hash",compensation_action=None)

    def execute(self,invocation):
        call=self._call(invocation)
        review=validate_result_review(self.workspace.read_json(call["inputs"]["result_review_sha256"]))
        if self.isolated:
            from .experiment_feedback import build_feedback
            decision = build_feedback(self.workspace.store.view(StateRef.parse(call['source_state_ref'])),call,review)
            reference = self.workspace.write_json(decision)
            from .research_cycle import build_cycle_record
            cycle = build_cycle_record(source_state_ref=call['source_state_ref'], result_review=review,
                action=decision['action'], reason=decision['reason'], next_objective=decision['next_objective'],
                created_at=call['created_at'])
            cycle_ref = self.workspace.write_json(cycle)
            return self._complete(call,reason='policy_selected_explicit_experiment_feedback',
                outputs={'feedback_decision_sha256':reference['sha256'],'research_cycle_sha256':cycle_ref['sha256']},
                artifacts=[reference['sha256'],cycle_ref['sha256']])
        action=FEEDBACK_ACTIONS[self.capability_id]
        target = str((review["findings"] or review["limitations"])[0])
        route = {"repair":"code_repair", "revise_proposal":"experiment_redesign",
                 "supplement_evidence":"evidence_acquisition", "expand_experiment":"experiment_expansion",
                 "stop":"terminal"}[action]
        reason = f"Policy selected {action} after {review['verdict']}: {target}"
        body={"schema_version":FEEDBACK_DECISION_SCHEMA,"source_state_ref":StateRef.parse(call["source_state_ref"]).as_dict(),
              "result_review_sha256":_digest(review),"action":action,"reason":reason,
              "next_objective":None if action=="stop" else target,
              "review_verdict":review["verdict"], "target_problem":target,
              "parameters":{"route":route,"change_scope":"review_bound"},
              "created_at":call["created_at"]}
        from .skill_contracts import canonical_sha256
        decision=validate_feedback_decision({**body,"decision_id":"experiment-feedback-"+canonical_sha256(body)})
        reference=self.workspace.write_json(decision)
        return self._complete(call,reason="policy_selected_experiment_feedback",
            outputs={"feedback_decision_sha256":reference["sha256"]},artifacts=[reference["sha256"]])


class ExperimentEvidenceRequestSkill(_ProposalSkill):
    def __init__(self, workspace):
        super().__init__(workspace)
        self._spec = build_skill_spec(skill_id="skill.experiment.evidence-request", skill_version="v1",
            capability_id=EVIDENCE_REQUEST_CAPABILITY,
            input_schema={"feedback_decision_sha256":"sha256"},
            output_schema={"evidence_request_sha256":"sha256"},
            required_permissions=["filesystem_read","filesystem_write"], evidence_requirement="none",
            failure_classes=["harness_failure","plan_error"], idempotency="content_hash",
            compensation_action=None)

    def execute(self, invocation):
        call = self._call(invocation)
        decision_sha = str(call["inputs"]["feedback_decision_sha256"])
        decision = validate_feedback_decision(self.workspace.read_json(decision_sha))
        if decision["action"] != "supplement_evidence":
            raise ArtifactValidationError("Experiment evidence request requires supplement feedback.")
        body = {"schema_version":EXPERIMENT_EVIDENCE_REQUEST_SCHEMA,
                "source_state_ref":StateRef.parse(call["source_state_ref"]).as_dict(),
                "feedback_decision_sha256":decision_sha,
                "target_problem":decision["target_problem"], "status":"open",
                "created_at":call["created_at"]}
        from .skill_contracts import canonical_sha256
        request = validate_experiment_evidence_request(
            {**body,"request_id":"experiment-evidence-request-"+canonical_sha256(body)})
        reference = self.workspace.write_json(request)
        return self._complete(call, reason="reviewed_experiment_evidence_need_recorded",
            outputs={"evidence_request_sha256":reference["sha256"]}, artifacts=[reference["sha256"]],
            outcome="inconclusive")


class ExperimentCapabilityPack:
    def __init__(self,workspace,*,codex_adapter,work_root,python_executable,runner,reviewer,isolated=False,grouped=False,repairable=False,separated=False):
        self.workspace,self.codex_adapter,self.work_root,self.python_executable=workspace,codex_adapter,work_root,python_executable
        self.runner,self.reviewer=runner,reviewer
        self.isolated=isolated
        self.grouped=grouped
        self.repairable=repairable
        self.separated=separated

    def skills(self):
        from .experiment_qualification import ExperimentCodeReviewSkill
        return [ExperimentCodeGenerateSkill(self.workspace,self.codex_adapter,work_root=self.work_root,
                    python_executable=self.python_executable,isolated=self.isolated,grouped=self.grouped,repairable=self.repairable,separated=self.separated),
                ExperimentCodeReviewSkill(self.workspace,self.reviewer) if self.separated else ExperimentImplementationReviewSkill(self.workspace,self.reviewer,grouped=self.grouped),
                ExperimentRunSkill(self.workspace,self.runner,isolated=self.isolated,grouped=self.grouped,separated=self.separated),ExperimentResultReviewSkill(self.workspace,self.reviewer,grouped=self.grouped),
                ExperimentEvidenceRequestSkill(self.workspace),
                *(ExperimentFeedbackDecisionSkill(self.workspace,capability,isolated=self.isolated) for capability in FEEDBACK_ACTIONS)]


EXPERIMENT_CAPABILITIES=(CODE_GENERATE_CAPABILITY,IMPLEMENTATION_REVIEW_CAPABILITY,EXPERIMENT_RUN_CAPABILITY,
                         RESULT_REVIEW_CAPABILITY,*FEEDBACK_ACTIONS,EVIDENCE_REQUEST_CAPABILITY)

