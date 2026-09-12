"""Local experiment coding, implementation review, execution, and feedback records."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .skill_contracts import canonical_sha256
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, _checked_path


IMPLEMENTATION_SCHEMA = "edara.experiment-implementation/v1"
ISOLATED_IMPLEMENTATION_SCHEMA = "edara.experiment-implementation/v2"
GROUPED_IMPLEMENTATION_SCHEMA = "edara.experiment-implementation/v3"
EARLY_IMPLEMENTATION_SCHEMA = "edara.experiment-implementation/v4"
COLLECTION_IMPLEMENTATION_SCHEMA = "edara.experiment-implementation/v5"
IMPLEMENTATION_REVIEW_SCHEMA = "edara.experiment-implementation-review/v1"
EXPERIMENT_ATTEMPT_SCHEMA = "edara.experiment-attempt/v1"
ISOLATED_ATTEMPT_SCHEMA = "edara.experiment-attempt/v2"
EXPERIMENT_RESULT_SCHEMA = "edara.experiment-result/v1"
ISOLATED_RESULT_SCHEMA = "edara.experiment-result/v2"
GROUPED_RESULT_SCHEMA = "edara.experiment-result/v3"
RESULT_REVIEW_SCHEMA = "edara.experiment-result-review/v1"
PARTITIONED_RESULT_REVIEW_SCHEMA = "edara.experiment-result-review/v2"
FEEDBACK_DECISION_V1_SCHEMA = "edara.experiment-feedback-decision/v1"
FEEDBACK_DECISION_SCHEMA = "edara.experiment-feedback-decision/v2"
EXPLICIT_FEEDBACK_SCHEMA = 'edara.experiment-feedback-decision/v3'
EXPERIMENT_EVIDENCE_REQUEST_SCHEMA = "edara.experiment-evidence-request/v1"

CODEX_MODEL = "gpt-5.6-luna"
CODEX_REASONING_EFFORT = "medium"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_SECRET_NAMES = {
    "DEEPSEEK_API_KEY", "GLM_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY",
    "ANTHROPIC_API_KEY", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN",
}


def _sha(value: object, context: str) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _text(value: object, context: str, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ArtifactValidationError(f"{context} is missing.")
    return value.strip()


def _utc(value: object, context: str) -> str:
    text = _text(value, context)
    if not text.endswith("Z"):
        raise ArtifactValidationError(f"{context} is invalid.")
    try:
        datetime.fromisoformat(text[:-1] + "+00:00")
    except ValueError as error:
        raise ArtifactValidationError(f"{context} is invalid.") from error
    return text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _d_directory(path: Path, *, create: bool = False) -> Path:
    root = _checked_path(Path(path))
    if not root.is_absolute() or (os.name == "nt" and root.drive.casefold() != "d:"):
        raise StateStoreError("Experiment work requires an explicit D-drive directory.")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _string_list(value: object, context: str, *, nonempty: bool = False, unique: bool = True) -> list[str]:
    if not isinstance(value, list) or (nonempty and not value):
        raise ArtifactValidationError(f"{context} must be a list.")
    result = [_text(item, context) for item in value]
    if unique and len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return result


def _content_id(prefix: str, body: Mapping[str, object]) -> str:
    return prefix + "-" + canonical_sha256(body)


def validate_implementation(value: object) -> dict[str, object]:
    fields = {"schema_version", "implementation_id", "source_state_ref", "execution_card_sha256",
              "experiment_plan_sha256", "method_sha256", "resource_preparation_sha256",
              "codex", "work_directory", "command", "metrics_path", "files", "correspondence", "checks",
              "status", "summary", "created_at"}
    collection = isinstance(value, Mapping) and value.get('schema_version') == COLLECTION_IMPLEMENTATION_SCHEMA
    early = isinstance(value, Mapping) and value.get('schema_version') in {EARLY_IMPLEMENTATION_SCHEMA, COLLECTION_IMPLEMENTATION_SCHEMA}
    grouped = isinstance(value, Mapping) and value.get('schema_version') in {GROUPED_IMPLEMENTATION_SCHEMA, EARLY_IMPLEMENTATION_SCHEMA, COLLECTION_IMPLEMENTATION_SCHEMA}
    isolated = isinstance(value, Mapping) and value.get('schema_version') in {ISOLATED_IMPLEMENTATION_SCHEMA, GROUPED_IMPLEMENTATION_SCHEMA, EARLY_IMPLEMENTATION_SCHEMA, COLLECTION_IMPLEMENTATION_SCHEMA}
    if isolated:
        fields |= {'isolation', 'metric_checks', 'output_bindings', 'coding_rounds', 'source_artifacts'}
    if grouped:
        fields -= {'metric_checks'}
        fields |= {'measurement_plan_sha256', 'measurement_review_sha256'} | (set() if early else {'checker_sha256'})
    if collection:
        fields.remove('measurement_review_sha256')
        fields.add('definition_review_sha256')
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] not in {IMPLEMENTATION_SCHEMA, ISOLATED_IMPLEMENTATION_SCHEMA, GROUPED_IMPLEMENTATION_SCHEMA, EARLY_IMPLEMENTATION_SCHEMA, COLLECTION_IMPLEMENTATION_SCHEMA}:
        raise ArtifactValidationError("Experiment implementation fields differ.")
    StateRef.parse(value["source_state_ref"])
    for name in ("execution_card_sha256", "experiment_plan_sha256", "method_sha256", "resource_preparation_sha256"):
        _sha(value[name], f"Implementation {name}")
    if grouped:
        for name in (('measurement_plan_sha256', 'definition_review_sha256') if collection else ('measurement_plan_sha256', 'measurement_review_sha256') if early else ('measurement_plan_sha256', 'measurement_review_sha256', 'checker_sha256')):
            _sha(value[name], 'Grouped implementation ' + name)
    codex = value["codex"]
    if (not isinstance(codex, Mapping) or set(codex) != {"model", "reasoning_effort", "session_id", "usage"}
            or codex["model"] != CODEX_MODEL or codex["reasoning_effort"] != CODEX_REASONING_EFFORT):
        raise ArtifactValidationError("Implementation Codex identity differs from the frozen coding profile.")
    if not isolated or codex['session_id'] is not None:
        _text(codex["session_id"], "Codex session")
    if codex["usage"] is not None and (not isinstance(codex["usage"], Mapping)
            or any(type(item) is not int or item < 0 for item in codex["usage"].values())):
        raise ArtifactValidationError("Codex usage is invalid.")
    _d_directory(Path(_text(value["work_directory"], "Implementation work directory")))
    command = _string_list(value["command"], "Implementation command", nonempty=True, unique=not isolated)
    metrics_path = _text(value["metrics_path"], "Implementation metrics path")
    if Path(metrics_path).is_absolute() or ".." in Path(metrics_path).parts:
        raise ArtifactValidationError("Implementation metrics path escapes its work directory.")
    files = value["files"]
    if not isinstance(files, list) or not files:
        raise ArtifactValidationError("Implementation requires code files.")
    for row in files:
        if not isinstance(row, Mapping) or set(row) != {"path", "sha256", "size_bytes"}:
            raise ArtifactValidationError("Implementation file manifest differs.")
        path = _text(row["path"], "Implementation relative path")
        if Path(path).is_absolute() or ".." in Path(path).parts:
            raise ArtifactValidationError("Implementation file path escapes its work directory.")
        _sha(row["sha256"], "Implementation file hash")
        if type(row["size_bytes"]) is not int or row["size_bytes"] < 0:
            raise ArtifactValidationError("Implementation file size is invalid.")
    correspondence = value["correspondence"]
    if not isinstance(correspondence, list) or not correspondence:
        raise ArtifactValidationError("Implementation lacks execution-card correspondence.")
    for row in correspondence:
        if not isinstance(row, Mapping) or set(row) != {"step_id", "paths", "description"}:
            raise ArtifactValidationError("Implementation correspondence fields differ.")
        _text(row["step_id"], "Implementation step")
        _string_list(row["paths"], "Implementation step paths", nonempty=True)
        _text(row["description"], "Implementation correspondence description")
    _string_list(value["checks"], "Implementation checks")
    if value["status"] not in {"ready_for_review", "revision_required"}:
        raise ArtifactValidationError("Implementation status is invalid.")
    _text(value["summary"], "Implementation summary")
    _utc(value["created_at"], "Implementation creation time")
    if isolated:
        from .isolated_experiment import validate_isolated_implementation
        validate_isolated_implementation(value)
    body = {key: value[key] for key in fields if key != "implementation_id"}
    if value["implementation_id"] != _content_id("experiment-implementation", body):
        raise ArtifactValidationError("Implementation identity is not content-derived.")
    return dict(value)


def validate_implementation_review(value: object) -> dict[str, object]:
    fields = {"schema_version", "review_id", "source_state_ref", "implementation_sha256",
              "execution_card_sha256", "reviewer_identity", "reviewer_receipt_sha256",
              "verdict", "issues", "created_at"}
    collection=isinstance(value,Mapping) and value.get('schema_version')=='edara.experiment-implementation-review/v4'
    split=isinstance(value,Mapping) and value.get('schema_version')=='edara.experiment-implementation-review/v3'
    grouped=isinstance(value,Mapping) and value.get('schema_version') in {'edara.experiment-implementation-review/v2','edara.experiment-implementation-review/v3'}
    if grouped:
        fields |= {'checker_sha256','original_result_sha256'}
    if split:
        fields.add('review_parts')
    if collection:
        fields.add('definition_review_sha256')
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] not in {IMPLEMENTATION_REVIEW_SCHEMA,'edara.experiment-implementation-review/v2','edara.experiment-implementation-review/v3','edara.experiment-implementation-review/v4'}:
        raise ArtifactValidationError("Implementation review fields differ.")
    if collection:
        _sha(value['definition_review_sha256'],'Code review definition qualification')
    if grouped:
        _sha(value['checker_sha256'],'Reviewed checker')
        _sha(value['original_result_sha256'],'Review original result (zero before formal execution)')
    if split:
        if not isinstance(value['review_parts'],list) or not value['review_parts']:
            raise ArtifactValidationError('Implementation review lacks its parts.')
        covered=[]
        for index,part in enumerate(value['review_parts']):
            if not isinstance(part,Mapping) or set(part)!={'index','case_ids','input_sha256','receipt_sha256'} or part['index']!=index:
                raise ArtifactValidationError('Implementation review part identity differs.')
            _sha(part['input_sha256'],'Review part input')
            _sha(part['receipt_sha256'],'Review part receipt')
            _string_list(part['case_ids'],'Review part cases')
            if not part['case_ids']:
                raise ArtifactValidationError('Implementation review part omits its cases.')
            covered.extend(part['case_ids'])
        if len(covered)!=len(set(covered)) or value['reviewer_receipt_sha256']!=value['review_parts'][-1]['receipt_sha256']:
            raise ArtifactValidationError('Implementation review part coverage or final receipt differs.')
    StateRef.parse(value["source_state_ref"])
    for field in ("implementation_sha256", "execution_card_sha256", "reviewer_receipt_sha256"):
        _sha(value[field], f"Implementation review {field}")
    identity = value["reviewer_identity"]
    if not isinstance(identity, Mapping) or set(identity) != {"adapter_id", "model_id", "provider_endpoint_id"}:
        raise ArtifactValidationError("Implementation reviewer identity differs.")
    if value["verdict"] not in {"accepted", "revision_required"}:
        raise ArtifactValidationError("Implementation review verdict is invalid.")
    if not isinstance(value["issues"], list):
        raise ArtifactValidationError("Implementation review issues must be a list.")
    for issue in value["issues"]:
        if not isinstance(issue, Mapping) or set(issue) != {"code", "message", "scientific_change", "paths"}:
            raise ArtifactValidationError("Implementation review issue fields differ.")
        _text(issue["code"], "Implementation issue code")
        _text(issue["message"], "Implementation issue message")
        if not isinstance(issue["scientific_change"], bool):
            raise ArtifactValidationError("Implementation issue change class is invalid.")
        _string_list(issue["paths"], "Implementation issue paths")
    if (value["verdict"] == "accepted") != (not value["issues"]):
        raise ArtifactValidationError("Implementation review verdict contradicts its issues.")
    _utc(value["created_at"], "Implementation review time")
    body = {key: value[key] for key in fields if key != "review_id"}
    if value["review_id"] != _content_id("implementation-review", body):
        raise ArtifactValidationError("Implementation review identity is not content-derived.")
    return dict(value)


def validate_experiment_attempt(value: object) -> dict[str, object]:
    fields = {"schema_version", "attempt_id", "source_state_ref", "implementation_sha256",
              "implementation_review_sha256", "execution_card_sha256", "command", "started_at",
              "finished_at", "exit_code", "status", "stdout_sha256", "stderr_sha256",
              "output_files", "peak_memory_bytes"}
    isolated = isinstance(value, Mapping) and value.get('schema_version') == ISOLATED_ATTEMPT_SCHEMA
    if isolated:
        fields |= {'container_operation'}
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] not in {EXPERIMENT_ATTEMPT_SCHEMA, ISOLATED_ATTEMPT_SCHEMA}:
        raise ArtifactValidationError("Experiment attempt fields differ.")
    StateRef.parse(value["source_state_ref"])
    for field in ("implementation_sha256", "implementation_review_sha256", "execution_card_sha256",
                  "stdout_sha256", "stderr_sha256"):
        _sha(value[field], f"Experiment attempt {field}")
    _string_list(value["command"], "Experiment command", nonempty=True, unique=not isolated)
    _utc(value["started_at"], "Experiment start time")
    _utc(value["finished_at"], "Experiment finish time")
    if type(value["exit_code"]) is not int or value["status"] not in {"succeeded", "failed", "timed_out", "interrupted"}:
        raise ArtifactValidationError("Experiment process result is invalid.")
    if not isinstance(value["output_files"], list):
        raise ArtifactValidationError("Experiment outputs must be a list.")
    for row in value["output_files"]:
        if not isinstance(row, Mapping) or set(row) != {"path", "sha256", "size_bytes"}:
            raise ArtifactValidationError("Experiment output file manifest differs.")
        _text(row["path"], "Experiment output path")
        _sha(row["sha256"], "Experiment output hash")
        if type(row["size_bytes"]) is not int or row["size_bytes"] < 0:
            raise ArtifactValidationError("Experiment output size is invalid.")
    if value["peak_memory_bytes"] is not None and (type(value["peak_memory_bytes"]) is not int or value["peak_memory_bytes"] < 0):
        raise ArtifactValidationError("Experiment peak memory is invalid.")
    if isolated:
        from .isolated_experiment import validate_collected_operation
        validate_collected_operation(value['container_operation'])
    body = {key: value[key] for key in fields if key != "attempt_id"}
    if value["attempt_id"] != _content_id("experiment-attempt", body):
        raise ArtifactValidationError("Experiment attempt identity is not content-derived.")
    return dict(value)


def validate_experiment_result(value: object) -> dict[str, object]:
    if isinstance(value, Mapping) and value.get('schema_version') in {GROUPED_RESULT_SCHEMA,'edara.experiment-result/v4'}:
        from .grouped_measurements import validate_grouped_result
        return validate_grouped_result(value)
    fields = {"schema_version", "result_id", "source_state_ref", "attempt_sha256",
              "execution_card_sha256", "status", "measurements", "missing_artifacts", "created_at"}
    isolated = isinstance(value, Mapping) and value.get('schema_version') == ISOLATED_RESULT_SCHEMA
    if isolated:
        fields |= {'raw_artifacts', 'metric_checks', 'execution_validity'}
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] not in {EXPERIMENT_RESULT_SCHEMA, ISOLATED_RESULT_SCHEMA}:
        raise ArtifactValidationError("Experiment result fields differ.")
    StateRef.parse(value["source_state_ref"])
    _sha(value["attempt_sha256"], "Experiment result attempt")
    _sha(value["execution_card_sha256"], "Experiment result card")
    if value["status"] not in {"complete", "incomplete", "failed"}:
        raise ArtifactValidationError("Experiment result status is invalid.")
    if not isinstance(value["measurements"], list):
        raise ArtifactValidationError("Experiment measurements must be a list.")
    for item in value["measurements"]:
        if not isinstance(item, Mapping) or set(item) != {"metric", "value", "unit", "source_file"}:
            raise ArtifactValidationError("Experiment measurement fields differ.")
        _text(item["metric"], "Experiment metric")
        if isinstance(item["value"], bool) or not isinstance(item["value"], (int, float)):
            raise ArtifactValidationError("Experiment metric value is invalid.")
        _text(item["unit"], "Experiment metric unit")
        _text(item["source_file"], "Experiment metric source")
    _string_list(value["missing_artifacts"], "Missing experiment artifacts")
    _utc(value["created_at"], "Experiment result time")
    if isolated:
        from .isolated_experiment import validate_isolated_result
        validate_isolated_result(value)
    body = {key: value[key] for key in fields if key != "result_id"}
    if value["result_id"] != _content_id("experiment-result", body):
        raise ArtifactValidationError("Experiment result identity is not content-derived.")
    return dict(value)


def _validate_review_or_decision(value: object, *, result: bool) -> dict[str, object]:
    if result:
        schema, id_name, prefix = value.get('schema_version') if isinstance(value, Mapping) else None, "review_id", "experiment-result-review"
        fields = {"schema_version", id_name, "source_state_ref", "result_sha256", "execution_card_sha256",
                  "reviewer_identity", "reviewer_receipt_sha256", "verdict", "findings", "limitations", "created_at"}
        if schema == PARTITIONED_RESULT_REVIEW_SCHEMA:
            fields |= {'review_parts', 'synthesis_input_sha256'}
    else:
        schema, id_name, prefix = value.get("schema_version") if isinstance(value, Mapping) else None, "decision_id", "experiment-feedback"
        if schema == FEEDBACK_DECISION_V1_SCHEMA:
            fields = {"schema_version", id_name, "source_state_ref", "result_review_sha256", "action",
                      "reason", "next_objective", "created_at"}
        else:
            fields = {"schema_version", id_name, "source_state_ref", "result_review_sha256", "action",
                      "reason", "next_objective", "review_verdict", "target_problem", "parameters", "created_at"}
        if schema==EXPLICIT_FEEDBACK_SCHEMA:
            fields |= {'policy_turn_ref','selected_findings'}
    if (not isinstance(value, Mapping) or set(value) != fields
            or (result and schema not in {RESULT_REVIEW_SCHEMA, PARTITIONED_RESULT_REVIEW_SCHEMA})
            or (not result and schema not in {FEEDBACK_DECISION_V1_SCHEMA, FEEDBACK_DECISION_SCHEMA, EXPLICIT_FEEDBACK_SCHEMA})):
        raise ArtifactValidationError("Experiment review or decision fields differ.")
    StateRef.parse(value["source_state_ref"])
    if result:
        for field in ("result_sha256", "execution_card_sha256", "reviewer_receipt_sha256"):
            _sha(value[field], f"Result review {field}")
        if schema == PARTITIONED_RESULT_REVIEW_SCHEMA:
            _sha(value['synthesis_input_sha256'], 'Result synthesis input')
            if not isinstance(value['review_parts'], list) or not value['review_parts']:
                raise ArtifactValidationError('Result review part coverage is missing.')
            for index, part in enumerate(value['review_parts']):
                if (not isinstance(part, Mapping) or set(part) != {'index', 'input_sha256', 'receipt_sha256'}
                        or part['index'] != index):
                    raise ArtifactValidationError('Result review part binding differs.')
                for key in ('input_sha256', 'receipt_sha256'):
                    _sha(part[key], 'Result part binding')
        if value["verdict"] not in {"supports", "fails", "inconclusive", "execution_invalid"}:
            raise ArtifactValidationError("Experiment result verdict is invalid.")
        _string_list(value["findings"], "Result review findings", nonempty=True)
        _string_list(value["limitations"], "Result review limitations")
        identity = value["reviewer_identity"]
        if not isinstance(identity, Mapping) or set(identity) != {"adapter_id", "model_id", "provider_endpoint_id"}:
            raise ArtifactValidationError("Result reviewer identity differs.")
    else:
        _sha(value["result_review_sha256"], "Feedback review")
        if value["action"] not in {"repair", "revise_proposal", "supplement_evidence", "expand_experiment", "stop"}:
            raise ArtifactValidationError("Experiment feedback action is invalid.")
        _text(value["reason"], "Feedback decision reason")
        _text(value["next_objective"], "Feedback next objective", optional=True)
        if schema in {FEEDBACK_DECISION_SCHEMA,EXPLICIT_FEEDBACK_SCHEMA}:
            if value["review_verdict"] not in {"supports", "fails", "inconclusive", "execution_invalid"}:
                raise ArtifactValidationError("Feedback review verdict is invalid.")
            _text(value["target_problem"], "Feedback target problem")
            if not isinstance(value["parameters"], Mapping) or not value["parameters"]:
                raise ArtifactValidationError("Feedback parameters are missing.")
            for name, item in value["parameters"].items():
                _text(name, "Feedback parameter name")
                _text(item, "Feedback parameter value")
        if schema==EXPLICIT_FEEDBACK_SCHEMA:
            ref=ObjectRef.parse(value['policy_turn_ref'])
            if ref.kind!='turn_decision' or ref.run_id!=StateRef.parse(value['source_state_ref']).run_id:
                raise ArtifactValidationError('Feedback must bind this run\'s Policy turn.')
            _string_list(value['selected_findings'],'Selected feedback findings',nonempty=True)
    _utc(value["created_at"], "Experiment review or decision time")
    body = {key: value[key] for key in fields if key != id_name}
    if value[id_name] != _content_id(prefix, body):
        raise ArtifactValidationError("Experiment review or decision identity is not content-derived.")
    return dict(value)


def validate_result_review(value: object) -> dict[str, object]:
    return _validate_review_or_decision(value, result=True)


def validate_feedback_decision(value: object) -> dict[str, object]:
    return _validate_review_or_decision(value, result=False)


def validate_experiment_evidence_request(value: object) -> dict[str, object]:
    fields = {"schema_version", "request_id", "source_state_ref",
              "feedback_decision_sha256", "target_problem", "status", "created_at"}
    if (not isinstance(value, Mapping) or set(value) != fields
            or value["schema_version"] != EXPERIMENT_EVIDENCE_REQUEST_SCHEMA):
        raise ArtifactValidationError("Experiment evidence request fields differ.")
    StateRef.parse(value["source_state_ref"])
    _sha(value["feedback_decision_sha256"], "Experiment evidence request feedback")
    _text(value["target_problem"], "Experiment evidence request target")
    if value["status"] != "open":
        raise ArtifactValidationError("Experiment evidence request status is invalid.")
    _utc(value["created_at"], "Experiment evidence request time")
    body = {key: value[key] for key in fields if key != "request_id"}
    if value["request_id"] != _content_id("experiment-evidence-request", body):
        raise ArtifactValidationError("Experiment evidence request identity is not content-derived.")
    return dict(value)


EXPERIMENT_CODECS = tuple(ObjectCodec("research_artifact", schema, validator, "artifact_json") for schema, validator in (
    (IMPLEMENTATION_SCHEMA, validate_implementation),
    (ISOLATED_IMPLEMENTATION_SCHEMA, validate_implementation),
    (GROUPED_IMPLEMENTATION_SCHEMA, validate_implementation),
    (EARLY_IMPLEMENTATION_SCHEMA, validate_implementation),
    (COLLECTION_IMPLEMENTATION_SCHEMA, validate_implementation),
    (IMPLEMENTATION_REVIEW_SCHEMA, validate_implementation_review),
    ('edara.experiment-implementation-review/v2', validate_implementation_review),
    ('edara.experiment-implementation-review/v3', validate_implementation_review),
    ('edara.experiment-implementation-review/v4', validate_implementation_review),
    (EXPERIMENT_ATTEMPT_SCHEMA, validate_experiment_attempt),
    (ISOLATED_ATTEMPT_SCHEMA, validate_experiment_attempt),
    (EXPERIMENT_RESULT_SCHEMA, validate_experiment_result),
    (ISOLATED_RESULT_SCHEMA, validate_experiment_result),
    (GROUPED_RESULT_SCHEMA, validate_experiment_result),
    ('edara.experiment-result/v4', validate_experiment_result),
    (RESULT_REVIEW_SCHEMA, validate_result_review),
    (PARTITIONED_RESULT_REVIEW_SCHEMA, validate_result_review),
    (FEEDBACK_DECISION_V1_SCHEMA, validate_feedback_decision),
    (FEEDBACK_DECISION_SCHEMA, validate_feedback_decision),
    (EXPLICIT_FEEDBACK_SCHEMA, validate_feedback_decision),
    (EXPERIMENT_EVIDENCE_REQUEST_SCHEMA, validate_experiment_evidence_request),
))


def _manifest(root: Path, *, ignored: set[str] | None = None) -> list[dict[str, object]]:
    ignored = ignored or set()
    rows = []
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix()
        if relative in ignored or any(part in {".git", "__pycache__", ".pytest_cache"} for part in path.parts):
            continue
        data = path.read_bytes()
        rows.append({"path": relative, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)})
    return rows


class CodexCLIAdapter:
    """Run the installed Codex CLI with the frozen low-cost coding profile."""

    def __init__(self, executable: Path, *, timeout_seconds: int = 1800) -> None:
        resolved = shutil.which(str(executable))
        self.executable = Path(resolved) if resolved is not None else Path(executable)
        if not self.executable.is_file() or timeout_seconds <= 0:
            raise StateStoreError("Configured Codex CLI or timeout is unavailable.")
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _schema() -> dict[str, object]:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["status", "summary", "entrypoint", "arguments", "metrics_path", "correspondence", "checks"],
            "properties": {
                "status": {"type": "string", "enum": ["ready_for_review", "revision_required"]},
                "summary": {"type": "string", "minLength": 1},
                "entrypoint": {"type": "string", "minLength": 1},
                "arguments": {"type": "array", "items": {"type": "string"}},
                "metrics_path": {"type": "string", "minLength": 1},
                "correspondence": {"type": "array", "minItems": 1, "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["step_id", "paths", "description"],
                    "properties": {"step_id": {"type": "string"}, "paths": {"type": "array", "minItems": 1, "items": {"type": "string"}}, "description": {"type": "string"}},
                }},
                "checks": {"type": "array", "items": {"type": "string"}},
            },
        }

    def implement(self, *, work_directory: Path, bundle: Mapping[str, object], python_executable: Path,
                  source_state_ref: Mapping[str, object]) -> dict[str, object]:
        root = _d_directory(work_directory, create=True)
        if any(root.iterdir()):
            raise StateStoreError("A new Codex implementation requires an empty experiment directory.")
        python = Path(python_executable).resolve()
        if not python.is_file():
            raise StateStoreError("The experiment Python executable is unavailable.")
        schema_path, output_path, events_path = root / ".codex-output-schema.json", root / ".codex-result.json", root / ".codex-events.jsonl"
        schema_path.write_bytes(canonical_json_bytes(self._schema()))
        prompt = (
            "Implement the supplied E-DARA experiment execution bundle in this empty directory. "
            "Follow every scientific choice exactly. You may choose engineering structure and run small smoke checks. "
            "Remove smoke-test outputs before returning so the formal run starts without experiment results. "
            "Do not change algorithms, data splits, baselines, metrics, seeds, repetitions, or budgets. "
            "Do not access credentials or modify files outside this directory. Return the requested JSON.\n\n"
            + canonical_json_bytes(
                {
                    **bundle,
                    "allowed_environment": {"python_executable": str(python)},
                }
            ).decode("utf-8")
        )
        command = [str(self.executable), "--ask-for-approval", "never", "exec", "--ephemeral",
                   "--skip-git-repo-check",
                   "--sandbox", "workspace-write",
                   "--model", CODEX_MODEL, "--config", f'model_reasoning_effort="{CODEX_REASONING_EFFORT}"',
                   "--cd", str(root), "--json", "--output-schema", str(schema_path),
                   "--output-last-message", str(output_path), "-"]
        environment = {key: item for key, item in os.environ.items() if key.upper() not in _SECRET_NAMES}
        try:
            completed = subprocess.run(command, input=prompt, text=True, encoding="utf-8", errors="replace",
                                       capture_output=True, timeout=self.timeout_seconds, env=environment, cwd=root)
        except subprocess.TimeoutExpired as error:
            events_path.write_text(error.stdout or "", encoding="utf-8")
            raise StateStoreError("Codex coding task exceeded its configured timeout.") from error
        events_path.write_text(completed.stdout, encoding="utf-8")
        (root / ".codex-stderr.log").write_text(completed.stderr, encoding="utf-8")
        if completed.returncode != 0 or not output_path.is_file():
            raise StateStoreError("Codex coding task did not return a complete structured result.")
        try:
            result = json.loads(output_path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeError) as error:
            raise StateStoreError("Codex coding result is not valid JSON.") from error
        required = {"status", "summary", "entrypoint", "arguments", "metrics_path", "correspondence", "checks"}
        if not isinstance(result, Mapping) or set(result) != required:
            raise StateStoreError("Codex coding result fields differ from its output contract.")
        entrypoint = root / _text(result["entrypoint"], "Codex entrypoint")
        if not entrypoint.is_file() or root not in entrypoint.resolve().parents:
            raise StateStoreError("Codex result does not identify a generated experiment entrypoint.")
        metrics_path = _text(result["metrics_path"], "Codex metrics path")
        resolved_metrics = (root / metrics_path).resolve()
        if root not in resolved_metrics.parents:
            raise StateStoreError("Codex metrics path escapes its experiment directory.")
        session_id, usage = "unavailable", None
        for line in completed.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "thread.started":
                session_id = str(event.get("thread_id") or "unavailable")
            if event.get("type") == "turn.completed" and isinstance(event.get("usage"), Mapping):
                usage = {str(key): int(item) for key, item in event["usage"].items() if type(item) is int and item >= 0}
        body = {
            "schema_version": IMPLEMENTATION_SCHEMA,
            "source_state_ref": StateRef.parse(source_state_ref).as_dict(),
            "execution_card_sha256": _sha(bundle["execution_card_sha256"], "Coding card"),
            "experiment_plan_sha256": _sha(bundle["experiment_plan_sha256"], "Coding experiment plan"),
            "method_sha256": _sha(bundle["method_sha256"], "Coding method"),
            "resource_preparation_sha256": _sha(bundle["resource_preparation_sha256"], "Coding resources"),
            "codex": {"model": CODEX_MODEL, "reasoning_effort": CODEX_REASONING_EFFORT, "session_id": session_id, "usage": usage},
            "work_directory": str(root),
            "command": [str(python), str(entrypoint.resolve()), *_string_list(result["arguments"], "Codex arguments")],
            "metrics_path": metrics_path,
            "files": _manifest(root, ignored={schema_path.name, output_path.name, events_path.name,
                                                ".codex-stderr.log", Path(metrics_path).as_posix()}),
            "correspondence": list(result["correspondence"]),
            "checks": list(result["checks"]),
            "status": result["status"],
            "summary": result["summary"],
            "created_at": _now(),
        }
        return validate_implementation({**body, "implementation_id": _content_id("experiment-implementation", body)})


class LocalExperimentRunner:
    """Execute one reviewed Python implementation and capture its immutable outputs."""

    def __init__(self, *, python_executable: Path, timeout_seconds: int = 7200) -> None:
        self.python_executable = Path(python_executable).resolve()
        if not self.python_executable.is_file() or timeout_seconds <= 0:
            raise StateStoreError("Experiment Python or timeout is unavailable.")
        self.timeout_seconds = timeout_seconds

    def run(self, *, implementation: Mapping[str, object], review_sha256: str,
            source_state_ref: Mapping[str, object]) -> tuple[dict[str, object], bytes, bytes]:
        item = validate_implementation(implementation)
        root = _d_directory(Path(item["work_directory"]))
        command = list(item["command"])
        if Path(command[0]).resolve() != self.python_executable:
            raise StateStoreError("Formal experiment command uses another Python environment.")
        entrypoint = Path(command[1]).resolve()
        if root not in entrypoint.parents or not entrypoint.is_file():
            raise StateStoreError("Formal experiment entrypoint is outside its implementation directory.")
        recorded = {str(row["path"]): (str(row["sha256"]), int(row["size_bytes"]))
                    for row in item["files"]}
        ignored = {
            ".codex-output-schema.json", ".codex-result.json",
            ".codex-events.jsonl", ".codex-stderr.log", str(item["metrics_path"]),
        }
        current = {str(row["path"]): (str(row["sha256"]), int(row["size_bytes"]))
                   for row in _manifest(root, ignored=ignored)}
        if current != recorded:
            raise StateStoreError("Experiment implementation changed after its recorded review input.")
        metrics_file = (root / str(item["metrics_path"])).resolve()
        if metrics_file.is_file():
            metrics_file.unlink()
        before = {row["path"]: row["sha256"] for row in _manifest(root)}
        environment = {key: value for key, value in os.environ.items() if key.upper() not in _SECRET_NAMES}
        started = _now()
        status, exit_code = "failed", -1
        try:
            completed = subprocess.run(command, cwd=root, env=environment, capture_output=True,
                                       timeout=self.timeout_seconds)
            stdout, stderr, exit_code = completed.stdout or b"\n", completed.stderr or b"\n", completed.returncode
            status = "succeeded" if exit_code == 0 else "failed"
        except subprocess.TimeoutExpired as error:
            stdout, stderr, status, exit_code = error.stdout or b"\n", error.stderr or b"\n", "timed_out", -1
        finished = _now()
        current_sources = {str(row["path"]): (str(row["sha256"]), int(row["size_bytes"]))
                           for row in _manifest(root, ignored=ignored)}
        if current_sources != recorded:
            if status == "succeeded":
                status = "failed"
            stderr = stderr.rstrip(b"\n") + b"\nE-DARA: reviewed implementation changed during formal execution.\n"
        outputs = [row for row in _manifest(root)
                   if before.get(row["path"]) != row["sha256"] and not row["path"].startswith(".codex-")]
        body = {"schema_version": EXPERIMENT_ATTEMPT_SCHEMA,
                "source_state_ref": StateRef.parse(source_state_ref).as_dict(),
                "implementation_sha256": canonical_sha256(item),
                "implementation_review_sha256": _sha(review_sha256, "Implementation review"),
                "execution_card_sha256": item["execution_card_sha256"], "command": command,
                "started_at": started, "finished_at": finished, "exit_code": exit_code, "status": status,
                "stdout_sha256": hashlib.sha256(stdout).hexdigest(), "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
                "output_files": outputs, "peak_memory_bytes": None}
        attempt = validate_experiment_attempt({**body, "attempt_id": _content_id("experiment-attempt", body)})
        return attempt, stdout, stderr


def build_experiment_result(*, attempt: Mapping[str, object], execution_card_sha256: str,
                            source_state_ref: Mapping[str, object], measurements: Sequence[Mapping[str, object]],
                            missing_artifacts: Sequence[str]) -> dict[str, object]:
    record = validate_experiment_attempt(attempt)
    status = "failed" if record["status"] != "succeeded" else ("complete" if not missing_artifacts else "incomplete")
    body = {"schema_version": EXPERIMENT_RESULT_SCHEMA,
            "source_state_ref": StateRef.parse(source_state_ref).as_dict(),
            "attempt_sha256": canonical_sha256(record),
            "execution_card_sha256": _sha(execution_card_sha256, "Experiment result card"),
            "status": status, "measurements": [dict(item) for item in measurements],
            "missing_artifacts": list(missing_artifacts), "created_at": _now()}
    return validate_experiment_result({**body, "result_id": _content_id("experiment-result", body)})
