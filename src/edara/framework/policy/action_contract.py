"""Pure action contracts shared by Offers, validation, dispatch and audit packets.

No state, scientific judgment, authorization or budget is owned here. Historical
Offer/audit protocols keep their original projections; the new contract only
constrains structure and references supplied by the actual frozen packet.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Literal
from pydantic import ConfigDict, Field, ValidationError, model_validator
from ..domain.contracts import Contract, FrameworkError
from ..research.models import TRANSITIONS

ACTION_CONTRACT = "policy-action/v1"
INPUT_CONTRACT = "offer-input/v3"
V2_INPUT_CONTRACT = "offer-input/v2"
LEGACY_INPUT_CONTRACT = "offer-input/v1"
SCOPED_INPUT_CONTRACTS = {V2_INPUT_CONTRACT, INPUT_CONTRACT}
INPUT_CONTRACTS = {None, LEGACY_INPUT_CONTRACT, *SCOPED_INPUT_CONTRACTS}
TASK_CONSTRAINT_PROTOCOL = "mainline-task/v3"
TASK_BOUND_PROTOCOLS = {"mainline-task/v1", "mainline-task/v2", TASK_CONSTRAINT_PROTOCOL}
CONCLUSION_NOTE_ALIASES_V1 = {"/research_task/reopen_conditions_note": "/research_task/reopen_conditions"}
CONCLUSION_NOTE_ALIASES = CONCLUSION_NOTE_ALIASES_V1
MACHINE_FIELDS = {"target", "target_ref", "target_version", "expected_head", "parent_versions", "parent_refs",
                  "budget_microusd", "family_id", "contract_version", "mandate_version", "observation_id",
                  "execution_id", "job_id", "parameters", "action_contract_version", "input_contract_version", "review_policy_version", "section_refs", "page"}
DESIGN = {"idea", "method", "proposal"}
PREREQUISITE_KINDS = {"eligible": "version", "current_version": "version",
                      "admitted_evidence": "evidence", "resolved_requirement": "requirement"}
DEADLINES = {"before_method": "idea_to_method", "before_proposal": "method_to_proposal",
             "before_plan_design": "proposal_to_plan_design", "before_execution": "plan_to_execution",
             "before_synthesis": "result_to_synthesis", "before_writing": "study_to_writing"}

class Inquiry(Contract):
    problem_refs: tuple[str, ...] = Field(min_length=1)
    expected_information: str = Field(min_length=3)
    approach: str = Field(min_length=3)

class SearchTask(Inquiry):
    queries: tuple[str, ...] = Field(min_length=1)
    max_results: int = Field(default=5, ge=1)


class AtomEvidenceTask(SearchTask):
    problem_refs: tuple[str, ...] = ()
    requested_need: Literal['support', 'counterexample', 'boundary', 'extension']
    search_scope: str | None = Field(default=None, min_length=3,
        description='Required only when opening a new need; existing need scope is supplied by the system.')


class AtomEvidenceBatchMember(SearchTask):
    target_ref: str = Field(min_length=1)
    problem_refs: tuple[str, ...] = ()
    requested_need: Literal['support', 'counterexample', 'boundary', 'extension']
    search_scope: str | None = Field(default=None, min_length=3,
        description='Omit for an existing need; its original scope is supplied by the system.')


class AtomEvidenceBatchTask(Contract):
    members: tuple[AtomEvidenceBatchMember, ...] = Field(min_length=1, max_length=3)


def need_scope_schema(schema, parameters, catalog, *, batch=False):
    """Freeze conditional need fields once for schema and the original consumer.

    The consumer validates this exact schema, including all batch members, before
    binding machine fields. Historical schemas are never regenerated with this rule.
    """
    node = schema['$defs']['AtomEvidenceBatchMember'] if batch else schema
    targets = parameters.get('targets', []) if batch else [parameters]
    for target in targets:
        existing = {n['target']['requested_need']: n['target'] for n in target.get('existing_needs', [])}
        if target.get('evidence_target'):
            bound = target['evidence_target']
            existing[bound['requested_need']] = bound
        needs = list(dict.fromkeys([*target.get('available_needs', []), *existing]))
        for need in needs:
            condition = {'requested_need': {'const': need}}
            if batch:
                alias = next(k for k, v in catalog.items() if v['id'] == target['atom_id'])
                condition['target_ref'] = {'const': alias}
            rule = ({'properties': {'search_scope': {'enum': [existing[need]['search_scope'], None]}}}
                    if need in existing else {'required': ['search_scope'], 'properties': {
                        'search_scope': {'type': 'string', 'minLength': 3, 'pattern': r'\S'}}})
            node.setdefault('allOf', []).append({
                'if': {'properties': condition, 'required': list(condition)}, 'then': rule})

class ReadTask(Contract):
    purpose: str = Field(min_length=3)
    problem_refs: tuple[str, ...] = ()

class ResearchRouteTask(ReadTask):
    candidate_refs: tuple[str, ...] = ()

class ResearchBacktrackTask(ReadTask):
    basis_kind: Literal['review_rejection', 'stagnation', 'new_evidence']
    basis_ref: str = Field(min_length=1)


class PortfolioReviewTask(ReadTask):
    # One candidate is legal only for the single-eligible fallback; the frozen
    # offer schema raises minItems to 2 whenever at least two directions exist.
    candidate_refs: tuple[str, ...] = Field(min_length=1, max_length=3)


class AssessmentTask(Inquiry):
    evidence_refs: tuple[str, ...] = Field(min_length=1)

class Motivation(Contract):
    claim: str = Field(min_length=3)
    reason: str = Field(min_length=3)
    rq_refs: tuple[str, ...] = Field(min_length=1)

class AuthorTask(AssessmentTask):
    change: str = Field(min_length=3)
    motivation: Motivation | None = None
    reopen_reason: str | None = None

class InitialIdeaTask(AuthorTask):
    motivation: Motivation

class PlanAuthorTask(AuthorTask):
    target_rq_refs: tuple[str, ...] = Field(min_length=1)


class ReopenBasis(Contract):
    target_version: str = Field(min_length=1)
    trigger_kind: Literal['implementation_finding','new_evidence','user_change']
    trigger_ref: str = Field(min_length=1)
    affected_fields: tuple[str, ...] = Field(min_length=1)
    reason: str = Field(min_length=3)


class ReopenPlanAuthorTask(PlanAuthorTask):
    problem_refs: tuple[str, ...] = ()
    reopen_basis: ReopenBasis

class ResearchReopenBasis(ReopenBasis):
    trigger_kind: Literal['new_evidence','user_change','review_finding']

class ReopenAuthorTask(AuthorTask):
    problem_refs: tuple[str, ...] = ()
    reopen_basis: ResearchReopenBasis

class ReviewTask(ReadTask):
    approach: str | None = None
    expected_information: str | None = None

class Criterion(Contract):
    criterion: str = Field(min_length=1)
    assessment: str = Field(min_length=3)
    evidence_refs: tuple[str, ...] = ()

class Comparison(Contract):
    candidate_ref: str
    reason: str = Field(min_length=3)
    criteria: tuple[Criterion, ...] = Field(min_length=1)

class SelectionTask(Contract):
    comparison: tuple[Comparison, ...] = Field(min_length=1)
    uncertainty: tuple[str, ...] = ()


# The historical classes above retain their exact schemas for saved requests.
# Explanations do not authorize an action, change its evidence or create duties.
ExplanatoryText = str | tuple[str, ...]


class SelectionNotes(Contract):
    uncertainty: ExplanatoryText = ()
    limitations: ExplanatoryText = ()
    notes: ExplanatoryText = ()


class ConciseCriterion(SelectionNotes):
    criterion: str = Field(min_length=1)
    assessment: str = Field(min_length=3)
    evidence_refs: tuple[str, ...] = ()


class ConciseComparison(SelectionNotes):
    candidate_ref: str
    reason: str | None = Field(default=None, min_length=3)
    criteria: tuple[ConciseCriterion, ...] = ()


class ConciseSelectionTask(SelectionNotes):
    comparison: tuple[ConciseComparison, ...] = ()
    portfolio_id: str | None = Field(default=None, min_length=3, exclude_if=lambda value: value is None)


EXPLANATORY_SELECTION_FIELDS = frozenset({
    "uncertainty", "uncertainties", "limitations", "notes", "comments", "rationale", "explanation", "caveats",
    "strengths", "weaknesses", "risks", "assumptions",
})
_NON_EXPLANATORY_NAMES = MACHINE_FIELDS | {
    "verdict", "decision", "status", "qualification", "eligible", "evidence_refs", "source_refs",
    "candidate_ref", "comparison_refs", "requirements", "required_changes", "prerequisites",
    "output_requirements", "carried_limits", "permission", "permissions", "grant", "grants", "budget",
}
_NON_EXPLANATORY_TOKENS = {
    "budget", "grant", "grants", "permission", "permissions", "authorization", "verdict",
    "requirement", "requirements", "prerequisite", "prerequisites", "id", "ids", "ref", "refs",
}


def selection_explanation_scopes():
    """Only narrative positions; identities, references and judgments stay typed."""
    return ("/research_task", "/research_task/comparison/*", "/research_task/comparison/*/criteria/*")


def is_explanatory_selection_path(path):
    parts = tuple(path) if isinstance(path, (tuple, list)) else tuple(
        path.strip("/").split("/") if "/" in path else path.split("."))
    if not parts:
        return False
    name = str(parts[-1])
    base = name.removesuffix("_notes").removesuffix("_note")
    named_note = (base != name and base and base not in _NON_EXPLANATORY_NAMES
                  and not set(base.split("_")) & _NON_EXPLANATORY_TOKENS)
    if name not in EXPLANATORY_SELECTION_FIELDS and not named_note:
        return False
    parent = tuple(str(part) for part in parts[:-1])
    return (parent == ("research_task",) or
            len(parent) == 3 and parent[:2] == ("research_task", "comparison") and parent[2].isdigit() or
            len(parent) == 5 and parent[:2] == ("research_task", "comparison") and parent[2].isdigit()
            and parent[3] == "criteria" and parent[4].isdigit())


def is_explanatory_selection_value(value):
    return isinstance(value, str) or isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value)

class SearchDisposition(Contract):
    search_ref: str
    outcome: Literal['sources_selected', 'no_useful_sources', 'no_hits']
    reason: str = Field(min_length=3)
    source_refs: tuple[str, ...] = ()

class ConclusionTask(Contract):
    scope: str | dict
    evidence_refs: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    unresolved: tuple[str | dict, ...] = ()
    alternatives: tuple[str | dict, ...] = ()
    reopen_conditions: tuple[str | dict, ...] = ()
    r5_todos: tuple[str | dict, ...] = ()
    search_dispositions: tuple[SearchDisposition, ...] = ()

class GroupedSearchDisposition(Contract):
    search_refs: tuple[str, ...] = Field(min_length=1)
    outcome: Literal['sources_selected', 'no_useful_sources', 'no_hits', 'deferred']
    reason: str = Field(min_length=3)
    source_refs: tuple[str, ...] = ()

class GroupedConclusionTask(ConclusionTask):
    search_dispositions: tuple[SearchDisposition | GroupedSearchDisposition, ...] = ()

class PlanConclusionTask(Contract):
    scope: str | dict
    evidence_refs: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    unresolved: tuple[str | dict, ...] = ()

class LegacyQuestionTask(Contract):
    question: str = Field(min_length=3)
    status: Literal['needs_resources', 'needs_user_decision']
    options: tuple[str, ...] = ()
    independent_work_remaining: bool = False


class UnstructuredQuestionTask(LegacyQuestionTask):
    requirements: tuple[dict, ...] = Field(default=(), exclude_if=lambda value: not value)


def _resource_question_schema(schema):
    from ..experiments.catalog import ResourceNeed
    schema['allOf'] = [{
        'if': {'properties': {'status': {'const': 'needs_resources'}}},
        'then': {'properties': {'requirements': {'items': ResourceNeed.model_json_schema()}}},
    }]


class QuestionTask(UnstructuredQuestionTask):
    model_config = ConfigDict(json_schema_extra=_resource_question_schema)

    @model_validator(mode='after')
    def typed_resource_requirements(self):
        if self.status == 'needs_resources':
            from ..experiments.catalog import ResourceNeed
            for requirement in self.requirements:
                ResourceNeed.model_validate(requirement)
        return self


def unstructured_question_schema():
    """The delivered schema before resource requirements became conditional."""
    return {**UnstructuredQuestionTask.model_json_schema(), "title": "QuestionTask"}


def legacy_question_schema():
    """The exact pre-resource-request wire contract, including its title."""
    return {**LegacyQuestionTask.model_json_schema(), "title": "QuestionTask"}


@dataclass(frozen=True)
class ReferenceField:
    path: str
    kinds: tuple[str, ...]
    schema_path: tuple[str, ...]
    artifact_kind: str | None = None


@dataclass(frozen=True)
class ActionSpec:
    task: type[Contract]
    references: tuple[ReferenceField, ...] = ()
    target_kinds: tuple[str, ...] = ()
    output_kind: str = "problem"
    body_evidence: bool = False
    required_target: bool = False
    bound_work: bool = False


PROBLEMS = ReferenceField("problem_refs.*", ("problem",), ("properties", "problem_refs", "items"))
EVIDENCE = ReferenceField("evidence_refs.*", ("evidence",), ("properties", "evidence_refs", "items"))
MOTIVATION = ReferenceField("motivation.rq_refs.*", ("rq",), ("$defs", "Motivation", "properties", "rq_refs", "items"))
PLAN_RQS = ReferenceField("target_rq_refs.*", ("rq",), ("properties", "target_rq_refs", "items"))
PORTFOLIO_CANDIDATES = ReferenceField(
    "candidate_refs.*", ("version",), ("properties", "candidate_refs", "items"), "idea"
)
COMPARISON = (
    ReferenceField("comparison.*.candidate_ref", ("version",), ("$defs", "Comparison", "properties", "candidate_ref"), "idea"),
    ReferenceField("comparison.*.criteria.*.evidence_refs.*", ("evidence",), ("$defs", "Criterion", "properties", "evidence_refs", "items")),
)
CONCISE_COMPARISON = (
    ReferenceField("comparison.*.candidate_ref", ("version",), ("$defs", "ConciseComparison", "properties", "candidate_ref"), "idea"),
    ReferenceField("comparison.*.criteria.*.evidence_refs.*", ("evidence",), ("$defs", "ConciseCriterion", "properties", "evidence_refs", "items")),
)
CONCLUSION_REFS = (
    ReferenceField("evidence_refs.*", ("evidence", "version", "source", "outcome"), ("properties", "evidence_refs", "items")),
    ReferenceField("search_dispositions.*.search_ref", ("search",), ("$defs", "SearchDisposition", "properties", "search_ref")),
    ReferenceField("search_dispositions.*.source_refs.*", ("source",), ("$defs", "SearchDisposition", "properties", "source_refs", "items")),
)
GROUPED_CONCLUSION_REFS = (*CONCLUSION_REFS,
    ReferenceField("search_dispositions.*.search_refs.*", ("search", "search_group"),
                   ("$defs", "GroupedSearchDisposition", "properties", "search_refs", "items")),
    ReferenceField("search_dispositions.*.source_refs.*", ("source",),
                   ("$defs", "GroupedSearchDisposition", "properties", "source_refs", "items")),
)
SPECS = {
    "organize_evidence": ActionSpec(ReadTask, (PROBLEMS,)),
    "seek_evidence": ActionSpec(SearchTask, (PROBLEMS,)),
    "admit_evidence": ActionSpec(ReadTask, (PROBLEMS,), ("source", "upload", "paper"), required_target=True),
    "inspect": ActionSpec(ReadTask, (PROBLEMS,), ("source", "upload", "paper", "section", "version", "evidence", "search", "collection", "execution", "family", "policy_step", "outcome", "problem", "job")),
    "assess_evidence": ActionSpec(AssessmentTask, (PROBLEMS, EVIDENCE), body_evidence=True),
    "author_artifact": ActionSpec(AuthorTask, (PROBLEMS, EVIDENCE, MOTIVATION), ("version",), "artifact", True),
    "review_version": ActionSpec(ReviewTask, (PROBLEMS,), ("version",), "review", required_target=True),
    "review_portfolio": ActionSpec(PortfolioReviewTask, (PORTFOLIO_CANDIDATES,), output_kind="review"),
    "compare_candidates": ActionSpec(PortfolioReviewTask, (PORTFOLIO_CANDIDATES,), output_kind="review"),
    "select_candidate": ActionSpec(SelectionTask, COMPARISON, ("version",), required_target=True),
    "focus_candidate": ActionSpec(ReadTask, (PROBLEMS,), ("version",), required_target=True),
    "conclude": ActionSpec(ConclusionTask, CONCLUSION_REFS, ("version",), "conclusion"),
    "request_user_input": ActionSpec(QuestionTask),
    "review_result": ActionSpec(ReviewTask, (PROBLEMS,), ("version",), "review", required_target=True),
    "synthesize_study": ActionSpec(AuthorTask, (PROBLEMS, EVIDENCE, MOTIVATION), ("version",), "artifact", True),
    **{name: ActionSpec(ReadTask, (PROBLEMS,), ("version",), bound_work=True) for name in
       ("prepare_resources", "implement_experiment", "verify_implementation", "execute_experiment", "analyze_result", "handoff_writing")},
}
TASKS = {name: spec.task for name, spec in SPECS.items()}


def fail(code, message, *, field_path, expected, actual_ref_kind=None, actual=None,
         correctable=False, allowed_changes=(), suggestion=None):
    error = FrameworkError(code, message)
    error.diagnostics = {"classification": "task_contract", "failures": [{
        "code": code, "field_path": field_path, "expected": expected,
        "actual_ref_kind": actual_ref_kind, "actual": actual, "correctable": correctable,
        "allowed_changes": list(allowed_changes)}],
        "next_action": suggestion or ("correct_task_within_original_offer" if correctable else "observe_or_repair_contract")}
    raise error


def action_spec(action):
    if action not in SPECS:
        fail("contract_definition_invalid", "Action has no registered structural contract", field_path="action",
             expected=sorted(SPECS), actual=action, suggestion="register_the_action_before_dispatch")
    return SPECS[action]


def task_type(action, operation="", kind=None, target=None, *, input_contract=None, disposition_contract=None):
    if input_contract not in INPUT_CONTRACTS:
        raise FrameworkError("offer_contract_invalid", "Unsupported frozen Offer input contract")
    if action == 'seek_evidence' and operation == 'atom_evidence':
        return AtomEvidenceTask
    if action == 'seek_evidence' and operation == 'atom_evidence_batch':
        return AtomEvidenceBatchTask
    if action == 'focus_candidate' and operation in {'activate_path', 'backtrack'}:
        return ResearchBacktrackTask if operation == 'backtrack' else ResearchRouteTask
    if action in {"review_portfolio", "compare_candidates"}:
        return PortfolioReviewTask
    if action == "conclude" and operation in {"plan_reviewed", "plan_delivered", "preparation_ready"} and disposition_contract is None:
        return PlanConclusionTask
    if action == "conclude" and disposition_contract is not None:
        from .search_dispositions import PROTOCOL
        if disposition_contract != PROTOCOL:
            raise FrameworkError("offer_contract_invalid", "Unknown search disposition contract")
        return GroupedConclusionTask
    if action == "select_candidate" and operation == "withdraw":
        return ReadTask
    if input_contract == INPUT_CONTRACT and action == "select_candidate":
        return ConciseSelectionTask
    if input_contract is not None and action == "author_artifact" and kind == "idea" and not target:
        return InitialIdeaTask
    if action == "author_artifact" and kind == "experiment_plan":
        return ReopenPlanAuthorTask if operation == 'reopen' else PlanAuthorTask
    if action == 'author_artifact' and operation == 'reopen':
        return ReopenAuthorTask
    return action_spec(action).task


def reference_fields(action, operation="", *, input_contract=None, disposition_contract=None, artifact_kind=None):
    if action in {"review_portfolio", "compare_candidates"}:
        return (PROBLEMS, PORTFOLIO_CANDIDATES,)
    if action == 'seek_evidence' and operation == 'atom_evidence_batch':
        return (ReferenceField('members.*.target_ref', ('evidence',),
                               ('$defs','AtomEvidenceBatchMember','properties','target_ref')),)
    if action == 'focus_candidate' and operation == 'activate_path':
        return (PROBLEMS, ReferenceField('candidate_refs.*', ('version',), ('properties', 'candidate_refs', 'items')))
    if action == "conclude" and operation in {"plan_reviewed", "plan_delivered", "preparation_ready"} and disposition_contract is None:
        return CONCLUSION_REFS[:1]
    if action == "conclude" and disposition_contract is not None:
        return GROUPED_CONCLUSION_REFS
    if action == "select_candidate" and operation != "withdraw" and input_contract == INPUT_CONTRACT:
        return CONCISE_COMPARISON
    if action == "author_artifact" and artifact_kind == "experiment_plan":
        return (*action_spec(action).references, PLAN_RQS, *(
            (ReferenceField('reopen_basis.trigger_ref',('design_trigger',),('$defs','ReopenBasis','properties','trigger_ref')),)
            if operation=='reopen' else ()))
    if action == 'author_artifact' and operation == 'reopen':
        return (*action_spec(action).references,
            ReferenceField('reopen_basis.trigger_ref',('design_trigger',),('$defs','ResearchReopenBasis','properties','trigger_ref')))
    return (PROBLEMS,) if action == "select_candidate" and operation == "withdraw" else action_spec(action).references


def _matches(item, field):
    return item.get("kind") in field.kinds and (field.artifact_kind is None or item.get("artifact_kind") == field.artifact_kind)


def resolve_reference(alias, catalog, kinds, *, field_path, code="invalid_policy_selection", artifact_kind=None):
    item = catalog.get(alias) if isinstance(alias, str) else None
    if item is None or item.get("kind") not in kinds or artifact_kind and item.get("artifact_kind") != artifact_kind:
        fail(code, "Unknown or mistyped reference at " + field_path, field_path=field_path,
             expected={"ref_kinds": list(kinds), **({"artifact_kind": artifact_kind} if artifact_kind else {})},
             actual_ref_kind=(item or {}).get("kind"), actual=alias, correctable=True,
             allowed_changes=("reference_representation_preserving_bound_identity",) if code.startswith("audit_") else ("reference_alias_within_frozen_packet",))
    return item["id"]


def _walk(value, parts, path="research_task"):
    if not parts:
        yield path, value
    elif parts[0] == "*" and isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from _walk(child, parts[1:], path + "." + str(index))
    elif isinstance(value, dict) and parts[0] in value:
        yield from _walk(value[parts[0]], parts[1:], path + "." + parts[0])


def task_schema(action, operation, kind, target, catalog, *, input_contract=None, disposition_contract=None):
    typ = task_type(action, operation, kind, target, input_contract=input_contract, disposition_contract=disposition_contract)
    schema = typ.model_json_schema()
    if typ in {ReopenPlanAuthorTask, ReopenAuthorTask}:
        from .reopening import editable_fields
        definition = 'ReopenBasis' if typ is ReopenPlanAuthorTask else 'ResearchReopenBasis'
        schema['$defs'][definition]['properties']['target_version']={'const':target}
        schema['$defs'][definition]['properties']['affected_fields']['items']={'enum':sorted(editable_fields(kind))}
    fields = reference_fields(action, operation, input_contract=input_contract, disposition_contract=disposition_contract, artifact_kind=kind) if input_contract in SCOPED_INPUT_CONTRACTS else (
        (EVIDENCE, MOTIVATION) if typ is InitialIdeaTask else ())
    for field in fields:
        current = schema
        for segment in field.schema_path[:-1]:
            if not isinstance(current, dict) or segment not in current:
                fail("contract_definition_invalid", "Reference registry and task schema disagree", field_path=field.path,
                     expected=list(field.schema_path), actual=action, suggestion="fix_registry_schema_before_model_call")
            current = current[segment]
        if field.schema_path[-1] not in current:
            fail("contract_definition_invalid", "Reference registry points to an undeclared task field", field_path=field.path,
                 expected=list(field.schema_path), actual=action, suggestion="fix_registry_schema_before_model_call")
        allowed = [alias for alias, item in catalog.items() if _matches(item, field)]
        current[field.schema_path[-1]] = {"type": "string", "enum": allowed} if allowed else False
    # The exact candidate set is installed by offers.py for review_portfolio;
    # this generic schema must not guess it from an unfiltered catalog.
    return schema


def validate_task(task, *, action, operation, kind, target, catalog, input_contract=None, disposition_contract=None, frozen_schema=None):
    if frozen_schema:
        from jsonschema import Draft202012Validator
        errors = list(Draft202012Validator(frozen_schema).iter_errors(task))
        if errors:
            failure = FrameworkError('invalid_policy_selection', 'Scientific task violates its frozen action contract')
            failure.diagnostics = {'classification': 'task_contract', 'correctable': True, 'failures': [
                {'code': 'task_shape_invalid', 'field_path': '.'.join(map(str, ['research_task', *error.absolute_path])),
                 'expected': error.message, 'correctable': True,
                 'allowed_changes': ['task_fields_declared_by_frozen_offer']} for error in errors]}
            raise failure
    typ = task_type(action, operation, kind, target, input_contract=input_contract, disposition_contract=disposition_contract)
    if action == 'request_user_input' and frozen_schema == legacy_question_schema():
        typ = LegacyQuestionTask
    elif action == 'request_user_input' and frozen_schema == unstructured_question_schema():
        typ = UnstructuredQuestionTask
    try:
        value = typ.model_validate(task).model_dump(mode="json")
    except ValidationError as error:
        from ..execution.output_diagnostics import task_failure_diagnostics
        failure = FrameworkError("invalid_policy_selection", "Scientific task violates its frozen action contract")
        failure.diagnostics = task_failure_diagnostics(error, task, action=action)
        raise failure from error
    if input_contract in SCOPED_INPUT_CONTRACTS:
        for field in reference_fields(action, operation, input_contract=input_contract, disposition_contract=disposition_contract, artifact_kind=kind):
            for path, alias in _walk(value, field.path.split(".")):
                resolve_reference(alias, catalog, field.kinds, field_path=path, artifact_kind=field.artifact_kind)
    return value


def artifact_delivery_binding(value, *, target_ref, deadline, carried=False):
    """A current authored output has a delivery duty and a separate Review gate."""
    value = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    kind = value.get("artifact_kind")
    if (value.get("action") == "author_artifact" and kind in TRANSITIONS and not carried
            and target_ref == "action_output" and deadline == "action_completion"):
        return {"delivery_deadline": "action_completion", "required_by": TRANSITIONS[kind]}
    return None


def audit_reference_rules(value, observation, catalog, *, output_delivery=False, review_output=False):
    spec = action_spec(value["action"])
    versions = {v["version_id"]: v for v in observation.get("research", {}).get("artifacts", [])}
    kind = value.get("artifact_kind") or versions.get(value.get("target_version"), {}).get("kind")
    prerequisites = {condition: [alias for alias, item in catalog.items() if item["kind"] == ref_kind]
                     for condition, ref_kind in PREREQUISITE_KINDS.items()}
    if spec.output_kind == "conclusion":
        return {"prerequisite_refs": prerequisites,
                "output_targets": {"action_output": ["this_stage", "action_completion"]},
                "carried_targets": {"action_output": list(DEADLINES)}}
    problems = [alias for alias, item in catalog.items() if item["kind"] == "problem" and item["id"] in value.get("problem_ids", ())]
    outputs = {alias: ["this_stage", "action_completion", *DEADLINES] for alias in problems}
    carried = {alias: list(DEADLINES) for alias in problems}
    if spec.output_kind in {"artifact", "review"} and kind in TRANSITIONS:
        ordered, transition = list(TRANSITIONS.values()), TRANSITIONS[kind]
        stage = ordered.index(transition)
        due = [name for name, value in DEADLINES.items() if ordered.index(value) >= stage]
        later = [name for name, value in DEADLINES.items() if ordered.index(value) > stage]
        targets = ["action_output", *[alias for alias, item in catalog.items() if item["kind"] == "version" and item["id"] == value.get("target_version")]]
        outputs.update({alias: ["this_stage", *due] for alias in targets})
        carried.update({alias: later for alias in targets if later})
        if output_delivery and artifact_delivery_binding(value, target_ref="action_output", deadline="action_completion"):
            outputs["action_output"].append("action_completion")
        if review_output and spec.output_kind == "review":
            outputs["action_output"] = ["this_stage", "action_completion"]
            carried.pop("action_output", None)
    elif problems:
        outputs["action_output"] = ["this_stage", "action_completion", *DEADLINES]
        carried["action_output"] = list(DEADLINES)
    return {"prerequisite_refs": prerequisites, "output_targets": outputs, "carried_targets": carried}


def deadline_semantics(value, observation, catalog, rules, *, review_output=False):
    """Describe only deadlines actually admitted by this action's generated schema."""
    versions = {v["version_id"]: v for v in observation.get("research", {}).get("artifacts", [])}
    kind = value.get("artifact_kind") or versions.get(value.get("target_version"), {}).get("kind")
    result = {}
    for group, name in (("output_targets", "output_requirements"), ("carried_targets", "carried_limits")):
        targets = {}
        for target, deadlines in rules[group].items():
            meanings = {}
            for deadline in deadlines:
                delivery = artifact_delivery_binding(value, target_ref=target, deadline=deadline, carried=group == "carried_targets")
                if review_output and action_spec(value["action"]).output_kind == "review" and target == "action_output":
                    meaning = {"target_type": "review_output", "deadline": "action_completion",
                               "verification": "The independent Review must deliver this output; it is not an artifact-content requirement."}
                elif delivery:
                    meaning = {**delivery, "delivery": "The authored artifact must contain this requirement's specified content.",
                        "verification": "Independent Review of this exact current artifact verifies fulfillment.",
                        "on_draft_save": "open; creating a draft does not verify the requirement"}
                elif action_spec(value["action"]).output_kind == "conclusion":
                    meaning = {"verification": "Independent audit of this exact report" if deadline in {"this_stage", "action_completion"} else "Future obligation remains open", "deadline": deadline}
                elif target == "action_output" and kind in TRANSITIONS or catalog.get(target, {}).get("kind") == "version":
                    meaning = {"required_by": TRANSITIONS[kind] if deadline == "this_stage" else DEADLINES[deadline],
                               "verification": "Independent Review at the stated artifact gate"}
                else:
                    meaning = {"deadline": "action_completion" if deadline == "this_stage" else deadline,
                               "verification": "Resolve the bound research problem; no implicit artifact Gate"}
                meanings[deadline] = meaning
            targets[target] = meanings
        result[name] = targets
    return result



def plan_only(view):
    """New Plan scope is explicit; historical design/R5 observations keep their menus."""
    from ..research.policy import PLAN_POLICY
    mandate = view.get("mandate") or {}
    if view.get('research_tree'):
        return bool(mandate.get('plan_proposal_version_id'))
    return bool(mandate.get("preparation_plan_version_id")) or (
        mandate.get("target_stage") == "experiment_plan" and view.get("review_policy_version") == PLAN_POLICY)


def plan_rq_ids(proposal):
    """Only RQs actually covered by the exact Proposal can be delegated to a Plan."""
    payload = (proposal or {}).get("payload") or {}
    return sorted(payload.get("rq_coverage", {}))


def _independent_science_available(view):
    """Conservative pure check used only to suppress a premature user request."""
    raw_portfolio = view.get('idea_portfolio') or {}
    comparison = raw_portfolio if raw_portfolio.get('protocol') == 'candidate-comparison/v2' else {}
    portfolio = raw_portfolio if raw_portfolio.get('protocol') == 'idea-portfolio/v1' else {}
    if (portfolio.get('review_ready') or portfolio.get('selection_ready') or comparison and not comparison.get('exhausted')):
        return True
    if any(item.get('review_binding') for item in view.get('pending_author_reviews', [])):
        return True
    mandate = view.get('mandate') or {}
    if mandate.get('idea_portfolio') and not comparison:
        return False
    versions = view.get('research', {}).get('artifacts', [])
    selected = (view.get('research', {}).get('current_selection') or {}).get('version_id')
    eligible_ideas = [v for v in versions if v.get('kind') == 'idea'
                      and v.get('eligibility', {}).get('qualification') == 'eligible']
    if eligible_ideas and (selected in {v['version_id'] for v in eligible_ideas} or not mandate.get('idea_portfolio')):
        return True
    return any(v.get('kind') in {'method', 'proposal'}
               and v.get('eligibility', {}).get('qualification') == 'eligible' for v in versions)


def _evidence_search_satisfied(version, view):
    """Allow revision after post-review evidence arrives or bounded search is exhausted."""
    advisory = ((version or {}).get('eligibility') or {}).get('advisory_findings') or ()
    if any(isinstance(item, dict) and item.get('code') == 'post_review_evidence_available'
           and item.get('evidence_ids') for item in advisory):
        return True
    if (view.get('search_availability') or {}).get('available') is False:
        return True
    budget = view.get('budget')
    if isinstance(budget, dict) and int(budget.get('limit_microusd') or 0) > 0:
        from .budget_stage import search_budget_blocked
        if search_budget_blocked(budget):
            return True
    scope = view.get('research_scope')
    core_budget = view.get('core_evidence_budget') or {}
    if scope and 'topic_queries' in core_budget:
        from .research_scope import topic_query_contract
        topic_blocked = bool(topic_query_contract(scope, core_budget['topic_queries']).get('blocking_reason'))
        search_allowed = core_budget.get('search_allowed')
        atoms_exhausted = (isinstance(search_allowed, dict)
                           and not any(search_allowed.values()))
        if topic_blocked and (atoms_exhausted or not view.get('atom_evidence_targets')):
            return True
    return False


def binding_errors(action, kind, operation, target, parents, view):
    """Pure preconditions shared by Offer generation and final validation."""
    from .offers import reference_catalog
    research = view.get('research', {})
    raw_portfolio = view.get('idea_portfolio') or {}
    comparison = raw_portfolio if raw_portfolio.get('protocol') == 'candidate-comparison/v2' else {}
    portfolio = raw_portfolio if raw_portfolio.get('protocol') == 'idea-portfolio/v1' else {}
    versions = {v['version_id']: v for v in research.get('artifacts', [])}
    selected = (research.get('current_selection') or {}).get('version_id')
    if comparison and not comparison.get('selected_candidate_valid'):
        selected = None
    if target and target not in versions:
        return ['target_not_current']
    from .search_obligations import core_phase_errors
    version, errors = versions.get(target), core_phase_errors(view,action,operation)
    from ..research.design_oversight import is_oversight
    from ..research.repair_routing import DESIGN_PROTOCOLS
    routing = view.get('plan_repair_routing') or {}
    if is_oversight(((view.get('mandate') or {}).get('idea_portfolio') or {}).get('oversight_protocol')):
        if action == 'author_artifact' and kind == 'method':
            eligible = (view.get('idea_portfolio') or {}).get('eligible_version_ids', [])
            if not any(parent in eligible for parent in parents):
                errors.append('novelty_contrast_required')
        matched_routing = None
        for candidate in view.get('research', {}).get('artifacts', []):
            if candidate.get('version_id') != target:
                continue
            routes = candidate.get('design_repair_routing') or {}
            if routes:
                matched_routing = routes
                break
        if matched_routing is not None:
            routing = matched_routing
        elif (target and routing.get('plan_version_id') and target != routing.get('plan_version_id')
              and routing.get('priority_action') != 'user_scope'):
            routing = {}
    route_action = routing.get('priority_action')
    if route_action == 'user_scope' and action not in {'inspect', 'request_user_input'}:
        errors.append('plan_user_scope_decision_required')
    if (route_action == 'evidence_search' and action == 'author_artifact'
            and (kind == 'experiment_plan' or routing.get('protocol') in DESIGN_PROTOCOLS)
            and not _evidence_search_satisfied(version or versions.get(routing.get('plan_version_id')), view)):
        errors.append('plan_evidence_search_required')
    if (route_action == 'upstream_change' and action == 'author_artifact'
            and (kind == 'experiment_plan' or routing.get('protocol') in DESIGN_PROTOCOLS)):
        errors.append('plan_upstream_change_required')
    if view.get('research_tree'):
        from .research_tree import action_errors
        errors.extend(action_errors(view['research_tree'], {'action': action, 'artifact_kind': kind,
            'target_version': target, 'parent_versions': parents,
            'parameters': {'tree_operation': operation, 'status': operation}}))
    plan_scope = plan_only(view)
    proposal_id = (view.get('mandate') or {}).get('plan_proposal_version_id')
    proposal = versions.get(proposal_id)
    from .reopening import upstream_reopen
    if plan_scope and not upstream_reopen(view, action, kind, operation, target) and (action == 'author_artifact' or action == 'review_version' or
                       action == 'conclude' and operation in {'plan_reviewed','plan_delivered'}):
        if not proposal or proposal.get('kind') != 'proposal' or proposal.get('eligibility', {}).get('qualification') != 'eligible':
            errors.append('authorized_proposal_ineligible')
        if action == 'author_artifact' and kind != 'experiment_plan':
            errors.append('plan_scope_only')
        if version and (version.get('kind') != 'experiment_plan' or
                        version.get('payload', {}).get('proposal_version_id') != proposal_id):
            errors.append('plan_proposal_binding_mismatch')
        bound_parents = parents if action == 'author_artifact' else [d['version_id'] for d in (version or {}).get('dependencies', [])]
        if list(bound_parents) != [proposal_id]:
            errors.append('plan_proposal_binding_mismatch')
    preparation_scope = bool((view.get('mandate') or {}).get('preparation_plan_version_id'))
    if (preparation_scope and action == 'request_user_input'
            and view.get('preparation_responsibility') == 'system-preparation/v1'):
        errors.append('preparation_external_resources_via_implementation')
    if preparation_scope and action == 'author_artifact':
        requests = {r['request_id'] for r in view.get('requests', [])
                    if r.get('plan_version_id') == view['mandate']['preparation_plan_version_id']
                    and r.get('expected_mandate_version') == view['mandate'].get('mandate_version')}
        allowed = any(r.get('request_id') in requests and isinstance(r.get('answer'), dict)
                      and r['answer'].get('resolution') == 'revise_plan' for r in view.get('responses', []))
        if not allowed and view.get('preparation_responsibility') != 'system-preparation/v1':
            errors.append('user_design_choice_required')
    if (preparation_scope and action == 'implement_experiment'
            and view.get('preparation_responsibility') == 'system-preparation/v1'
            and any(item.get('plan_version_id') == target for item in view.get('preparation_design_tasks', []))):
        errors.append('preparation_design_pending')
    if preparation_scope and action == 'conclude' and operation == 'plan_reviewed':
        errors.append('preparation_delivery_required')
    if action == 'conclude' and operation == 'inconclusive':
        from .search_obligations import source_revision
        if any(source_revision(view, p['version_id']) for p in view.get('pending_author_reviews', [])):
            errors.append('candidate_source_revision_available')
    if action == 'request_user_input':
        from .search_obligations import source_revision
        if any(source_revision(view, p['version_id']) for p in view.get('pending_author_reviews', [])):
            errors.append('candidate_source_revision_available')
        elif not plan_scope and not view.get('offline_policy_unconfigured') and _independent_science_available(view):
            errors.append('independent_work_remaining')
    if action == 'conclude' and operation == 'preparation_ready':
        if not preparation_scope or not any(p.get('plan_version_id') == target for p in view.get('experiments', {}).get('preparations', [])):
            errors.append('preparation_incomplete')
    search_work = view.get('search_obligations') or {}
    from .search_obligations import POLICIES
    if search_work.get('protocol') in POLICIES:
        if action == 'author_artifact' and not search_work.get('topic_search', {}).get('completed'):
            errors.append('topic_search_required')
        if action == 'review_version' and version:
            codes = {'topic_search_required', 'atom_search_required', 'technical_basis_unbound',
                     'atom_search_technical_pending', 'atom_search_unknown'}
            errors.extend(x.get('code') for x in version.get('eligibility', {}).get('blocking_reasons', [])
                          if isinstance(x, dict) and x.get('code') in codes)
    core = view.get('topic_core') or {}
    needs_core = action == 'author_artifact' or (action == 'assess_evidence' and
        view.get('task_constraint_protocol') in {'mainline-task/v2', TASK_CONSTRAINT_PROTOCOL})
    if needs_core and core.get('protocol') == 'topic-core-first-atom/v2' and not core.get('usable_for_idea'):
        errors.extend(core.get('blocking_reasons') or ['topic_core_not_ready'])
    if action == 'author_artifact':
        from .search_obligations import source_revision
        if (version and any(p['version_id'] == target for p in view.get('pending_author_reviews', []))
                and not source_revision(view, target)):
            errors.append('author_review_required')
        from .reopening import RESEARCH_PROTOCOL, advancing
        if (version and view.get('qualified_reopen_protocol') == RESEARCH_PROTOCOL
                and version.get('eligibility', {}).get('qualification') == 'eligible' and operation != 'reopen'):
            errors.append('qualified_plan_requires_new_basis' if version['kind'] == 'experiment_plan' else 'qualified_research_requires_new_basis')
        if kind == 'idea' and not target and advancing(view) and not portfolio and not comparison:
            errors.append('qualified_route_progress_available')
        if kind not in DESIGN and not (plan_scope and (kind == 'experiment_plan' or routing.get('protocol') in DESIGN_PROTOCOLS)):
            errors.append('artifact_kind_outside_design_protocol')
        if (kind == 'experiment_plan' and (view.get('research_tree') or {}).get('completion_target') in {'plan_reviewed','plan_delivered'}
                and view.get('run_requirements', {}).get('required') and not view['run_requirements'].get('search_completed')):
            errors.append('supplementary_search_required')
        if kind == 'experiment_plan' and not plan_rq_ids(proposal):
            errors.append('proposal_rq_coverage_missing')
        if kind == 'idea' and not any(r['kind'] == 'evidence' for r in reference_catalog(view).values()):
            errors.append('body_evidence_required')
        if kind == 'idea' and (not target or operation == 'fork'):
            active = [c for c in view.get('candidates', []) if c.get('active', True)]
            if len(active) >= (view.get('mandate') or {}).get('candidate_max', 3):
                errors.append('candidate_capacity')
            if portfolio and portfolio.get('initial_candidate_count', 0) >= portfolio.get('direction_target', 3):
                errors.append('idea_portfolio_direction_limit')
            if portfolio and (
                    any(not item.get('review_completed') for item in portfolio.get('candidates', []))
                    or bool(portfolio.get('repairs_remaining'))):
                errors.append('idea_portfolio_active_direction_pending')
            if comparison and len(comparison.get('candidates', [])) >= comparison.get('config', {}).get('max_candidates', 3):
                errors.append('candidate_comparison_capacity')
            if comparison and len(comparison.get('candidates', [])) >= comparison.get('config', {}).get('initial_candidates', 2) and not comparison.get('may_create_third_candidate'):
                errors.append('candidate_comparison_expansion_not_supported')
        if kind == 'idea' and target and portfolio:
            current = next((item for item in portfolio.get('candidates', [])
                            if item.get('version_id') == target), None)
            winner_reopen = bool(
                operation == 'reopen'
                and portfolio.get('winner_reopen_available')
                and target == portfolio.get('winner_version_id')
                and target == selected
            )
            if (current and current.get('review_completed')
                    and current.get('qualification') == 'eligible'
                    and not winner_reopen):
                errors.append('idea_portfolio_candidate_already_eligible')
            recovery = source_revision(view, target)
            if (current and current.get('repairs_used', 0) >= portfolio.get('config', {}).get('repair_limit_per_lineage', 2)
                    and not winner_reopen
                    and not recovery):
                errors.append('idea_portfolio_repair_limit')
            if recovery and current and int(current.get('source_revisions') or 0) >= 1:
                errors.append('idea_portfolio_source_revision_limit')
        if kind == 'idea' and target and comparison:
            current = next((item for item in comparison.get('candidates', []) if item.get('version_id') == target), None)
            selected_reopen = bool(operation == 'reopen' and target == selected
                                   and any(c.get('target_version') == target for c in view.get('plan_reopen_candidates', [])))
            if current and current.get('qualification') == 'eligible' and not selected_reopen:
                errors.append('candidate_already_eligible')
            recovery = source_revision(view, target)
            if current and current.get('repairs_used', 0) >= comparison.get('config', {}).get('repair_limit_per_lineage', 2) and not recovery:
                errors.append('candidate_repair_limit')
            if recovery and current and current.get('source_revisions', 0) >= 1:
                errors.append('candidate_source_revision_limit')
            if not recovery and not selected_reopen and (target != comparison.get('first_unresolved_version_id') or not comparison.get('comparison_performed')):
                errors.append('candidate_comparison_order_required')
        if version and any(p.get('version_id') == target for p in view.get('technical_pending', [])):
            errors.append('recover_original_review')
        parent_kind = {'method': 'idea', 'proposal': 'method', 'experiment_plan': 'proposal'}.get(kind)
        if parent_kind:
            ps = [versions[p] for p in parents if versions.get(p, {}).get('kind') == parent_kind]
            if len(ps) != 1 or ps[0].get('eligibility', {}).get('qualification') != 'eligible':
                errors.append('parent_ineligible')
            elif kind == 'method' and not view.get('research_tree') and ps[0]['version_id'] != selected:
                errors.append('parent_not_selected')
            if kind == 'method' and portfolio:
                if not portfolio.get('selection_ready'):
                    errors.append('idea_portfolio_selection_required')
                elif len(ps) != 1 or ps[0]['version_id'] != portfolio.get('winner_version_id') or ps[0]['version_id'] != selected:
                    errors.append('idea_portfolio_winner_required')
            if kind == 'method' and comparison and (not selected or len(ps) != 1 or ps[0]['version_id'] != selected
                    or selected != comparison.get('selectable_version_id')):
                errors.append('candidate_comparison_selection_required')
    if comparison and not selected and action == 'focus_candidate':
        if target != comparison.get('first_unresolved_version_id') or not comparison.get('comparison_performed') or operation == 'backtrack':
            errors.append('candidate_comparison_order_required')
    if comparison and not selected and action == 'conclude' and not comparison.get('exhausted'):
        errors.append('candidate_comparison_work_remaining')
    if action == 'select_candidate' and operation != 'withdraw':
        if not version or version['kind'] != 'idea' or version.get('eligibility', {}).get('qualification') != 'eligible':
            errors.append('candidate_ineligible')
        if portfolio:
            if not portfolio.get('selection_ready'):
                errors.append('idea_portfolio_review_required')
            elif target != portfolio.get('winner_version_id'):
                errors.append('idea_portfolio_frontier_mismatch')
        if comparison:
            if target in comparison.get('duplicate_version_ids', []):
                errors.append('candidate_confirmed_duplicate')
            elif target != comparison.get('selectable_version_id'):
                errors.append('candidate_comparison_order_required')
    if action == 'review_portfolio':
        if not portfolio:
            errors.append('idea_portfolio_not_enabled')
        elif portfolio.get('reselect_exhausted'):
            errors.append('idea_portfolio_reselection_limit')
        elif not portfolio.get('review_ready'):
            if portfolio.get('review_failure'):
                errors.append('idea_portfolio_review_failed')
            elif portfolio.get('repairs_remaining'):
                errors.append('idea_portfolio_repair_required')
            elif portfolio.get('operators_unique') is False:
                errors.append('idea_portfolio_operator_conflict')
            else:
                errors.append('idea_portfolio_review_not_ready')
        candidate_ids = set(portfolio.get('review_candidate_ids') or {
            item.get('version_id') for item in portfolio.get('candidates', [])})
        if not parents or set(parents) != candidate_ids:
            errors.append('idea_portfolio_candidate_set_mismatch')
    if action == 'compare_candidates':
        candidate_ids = set(comparison.get('candidate_version_ids', []))
        if not comparison:
            errors.append('candidate_comparison_not_enabled')
        elif not comparison.get('comparison_ready'):
            errors.append('candidate_comparison_not_ready')
        if len(parents) not in {2, 3} or set(parents) != candidate_ids:
            errors.append('candidate_comparison_candidate_set_mismatch')
    if action == 'review_version' and (version or {}).get('kind') == 'idea' and comparison:
        target_row = next((item for item in comparison.get('candidates', []) if item.get('version_id') == target), None)
        if not comparison.get('comparison_performed'):
            errors.append('candidate_comparison_required')
        elif target_row and target in comparison.get('duplicate_version_ids', []):
            errors.append('candidate_confirmed_duplicate')
        elif target != comparison.get('first_unresolved_version_id'):
            errors.append('candidate_comparison_order_required')
    if action == 'review_version' and version and version.get('eligibility', {}).get('qualification') == 'stale':
        errors.append('stale_dependencies')
    if action == 'conclude' and operation == 'design_ready':
        if not version or version['kind'] != 'proposal' or version.get('eligibility', {}).get('qualification') != 'eligible':
            errors.append('design_not_ready')
    if action == 'conclude' and operation == 'proposal_reviewed':
        if not version or version['kind'] != 'proposal' or not version.get('eligibility', {}).get('review_completed'):
            errors.append('proposal_review_incomplete')
    if action == 'conclude' and operation == 'plan_reviewed':
        from ..research.policy import PLAN_POLICY
        qualification = (version or {}).get('eligibility', {})
        if not plan_scope:
            errors.append('plan_scope_required')
        if (not version or version.get('kind') != 'experiment_plan' or
                qualification.get('qualification') != 'eligible' or not qualification.get('review_completed') or
                qualification.get('review_policy_version') != PLAN_POLICY or
                qualification.get('required_reviewer_count') != 1 or qualification.get('completed_reviewer_count') != 1):
            errors.append('plan_review_incomplete')
    if plan_scope and action == 'conclude' and operation in {'design_ready', 'proposal_reviewed'}:
        errors.append('plan_review_required')
    if plan_scope and action == 'conclude' and operation == 'direction_abandoned':
        errors.append('plan_scope_only')
    if action == 'conclude' and operation in {'design_ready', 'proposal_reviewed', 'inconclusive'}:
        requirement = view.get('run_requirements', {})
        if requirement.get('required') and not requirement.get('search_completed'):
            errors.append('supplementary_search_required')
    from .plan_completion import closing_binding
    if closing_binding(view, action, kind, operation, target, parents):
        deferred = {'authorized_proposal_ineligible','parent_ineligible','topic_search_required','topic_core_not_ready',
                    'supplementary_search_required','author_review_required','recover_original_review'}
        if action == 'review_version':
            deferred.update({'atom_search_required', 'technical_basis_unbound'})
        if action == 'review_version' and all(isinstance(r, dict) and r.get('code') == 'parent_ineligible'
                for r in (version or {}).get('eligibility', {}).get('blocking_reasons', [])):
            deferred.add('stale_dependencies')
        errors = [e for e in errors if e not in deferred]
    if action == 'conclude' and operation == 'plan_delivered':
        if (view.get('research_tree') or {}).get('final_plan_review_required') and not (version or {}).get('eligibility', {}).get('review_completed'):
            errors.append('final_plan_review_required')
        if (view.get('research_tree') or {}).get('completion_target') != 'plan_delivered' or not version or version.get('kind') != 'experiment_plan':
            errors.append('plan_delivery_incomplete')
        elif not (view.get('research_tree') or {}).get('delivery') and version.get('eligibility',{}).get('qualification') != 'eligible':
            errors.append('plan_delivery_basis_required')
    return errors


def decision_operation(value):
    """Read the compiled operation identically in all validation paths."""
    params = value.get('parameters', {})
    if value['action'] == 'author_artifact' and params.get('reopen_basis'):
        return 'reopen'
    if value['action'] == 'seek_evidence':
        return 'atom_evidence_batch' if params.get('members') else 'atom_evidence' if params.get('evidence_target') else 'search'
    return ('withdraw' if params.get('operation') == 'withdraw' else 'fork' if params.get('fork')
            else params.get('tree_operation') or params.get('status', ''))


def decision_diagnostics(value, view):
    """Validate machine bindings against current material without a new Gate."""
    value = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    if value.get("action_contract_version") is None:
        return []
    if value.get("action_contract_version") != ACTION_CONTRACT:
        return [{"code": "action_contract_unsupported", "field_path": "action_contract_version",
                 "expected": ACTION_CONTRACT, "actual": value.get("action_contract_version"),
                 "actual_ref_kind": None, "correctable": False, "allowed_changes": []}]
    from .offers import reference_catalog
    spec, catalog = action_spec(value["action"]), reference_catalog(view)
    identities = {item["id"]: item for item in catalog.values()}
    failures = []
    if value.get('action')=='author_artifact':
        from .reopening import PROTOCOLS as REOPEN_PROTOCOLS, basis_errors
        target=next((v for v in view.get('research',{}).get('artifacts',[]) if v['version_id']==value.get('target_version')),None)
        if (value.get('parameters',{}).get('reopen_contract') in REOPEN_PROTOCOLS and target
                and target.get('eligibility',{}).get('qualification')=='eligible'):
            failures.extend({'code':code,'field_path':'parameters.reopen_basis','correctable':False,'allowed_changes':[]}
                for code in basis_errors(value.get('parameters',{}).get('reopen_basis'),target['version_id'],view.get('plan_reopen_candidates',[]),kind=target['kind']))
            basis=value.get('parameters',{}).get('reopen_basis') or {}
            source=next((c for c in view.get('plan_reopen_candidates',[]) if c.get('trigger_ref')==basis.get('trigger_ref')),None)
            if source and source.get('source_sha256')!=value['parameters'].get('reopen_source_sha256'):
                failures.append({'code':'qualified_plan_reopen_source_changed','field_path':'parameters.reopen_basis',
                                 'correctable':False,'allowed_changes':[]})
    def check(identity, kinds, path):
        actual = identities.get(identity, {})
        if actual.get("kind") not in kinds:
            failures.append({"code": "action_reference_invalid", "field_path": path,
                "expected": {"ref_kinds": list(kinds)}, "actual": identity,
                "actual_ref_kind": actual.get("kind"), "correctable": False,
                "allowed_changes": [], "reason": "Compiled identities require a fresh bound Offer; the model cannot rewrite them"})
    for index, identity in enumerate(value.get("problem_ids", ())):
        check(identity, ("problem",), "problem_ids." + str(index))
    evidence_kinds = next((field.kinds for field in spec.references if field.path == "evidence_refs.*"), ("evidence",))
    for index, identity in enumerate(value.get("evidence_refs", ())):
        check(identity, evidence_kinds, "evidence_refs." + str(index))
    if value.get('action') == 'author_artifact' and value.get('artifact_kind') == 'experiment_plan':
        proposal_id = (view.get('mandate') or {}).get('plan_proposal_version_id')
        proposal = next((v for v in view.get('research', {}).get('artifacts', []) if v['version_id'] == proposal_id), None)
        rqs = value.get('parameters', {}).get('target_rq_ids', [])
        if not rqs or len(set(rqs)) != len(rqs) or not set(rqs) <= set(plan_rq_ids(proposal)):
            failures.append({'code': 'plan_rq_scope_invalid', 'field_path': 'parameters.target_rq_ids',
                'expected': plan_rq_ids(proposal), 'actual': rqs, 'actual_ref_kind': 'rq',
                'correctable': False, 'allowed_changes': []})
        for index, identity in enumerate(rqs):
            check(identity, ('rq',), 'parameters.target_rq_ids.' + str(index))
    if spec.body_evidence and not value.get("evidence_refs"):
        failures.append({"code": "body_evidence_required", "field_path": "evidence_refs", "expected": "nonempty admitted evidence",
                         "actual_ref_kind": None, "correctable": False, "allowed_changes": []})
    if value.get("target"):
        kinds = spec.target_kinds
        if value['action'] == 'seek_evidence' and value.get('parameters', {}).get('evidence_target'):
            kinds = ('evidence',)
        if (value['action'] == 'organize_evidence'
                and value.get('parameters', {}).get('core_operation') == 'core_exploration'
                and value['target'] == value['parameters'].get('core_target')):
            kinds = ('evidence',)
        if value["action"] == "admit_evidence":
            kinds = {"uploads": ("upload",), "sections": ("paper",)}.get(value.get("parameters", {}).get("source"), ("source",))
        check(value["target"], kinds, "target")
    operation = decision_operation(value)
    if spec.required_target and not value.get("target") and operation != "withdraw":
        failures.append({"code": "action_target_required", "field_path": "target", "expected": list(spec.target_kinds),
                         "actual_ref_kind": None, "correctable": False, "allowed_changes": []})
    if value.get("target_version") and value.get("expected_head") != value["target_version"]:
        failures.append({"code": "action_head_mismatch", "field_path": "expected_head", "expected": value["target_version"],
                         "actual": value.get("expected_head"), "actual_ref_kind": "version", "correctable": False, "allowed_changes": []})
    for index, identity in enumerate(value.get("parent_versions", ())):
        check(identity, ("version",), "parent_versions." + str(index))
    for code in binding_errors(value["action"], value.get("artifact_kind"), operation,
                               value.get("target_version"), value.get("parent_versions", ()), view):
        failures.append({"code": code, "field_path": "target_version" if value.get("target_version") else "parent_versions",
                         "expected": "current qualified action bindings", "actual_ref_kind": "version",
                         "correctable": False, "allowed_changes": []})
    return failures


def require_decision(value, view):
    failures = decision_diagnostics(value, view)
    if failures:
        error = FrameworkError("invalid_policy_decision", "; ".join(item["code"] for item in failures))
        error.diagnostics = {"classification": "task_contract", "failures": failures, "next_action": "observe_again"}
        raise error

