from __future__ import annotations

import hashlib
import re
import unicodedata
from types import MappingProxyType
from typing import Mapping, Sequence
from edara.errors import ArtifactValidationError
from .kernel_contracts import _model_name
from .contracts import canonical_json_bytes, validate_evidence
from .research_evidence_contracts import validate_evidence_prefix_verdict, validate_evidence_relation, validate_evidence_statement

PROBLEM_ANCHOR_SCHEMA = "edara.problem-anchor/v1"


PROPOSAL_EVIDENCE_VIEW_SCHEMA = "edara.proposal-evidence-view/v1"
PROPOSAL_EVIDENCE_VIEW_V2_SCHEMA = "edara.proposal-evidence-view/v2"
PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA = "edara.proposal-evidence-view/v3"
PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA = "edara.proposal-evidence-view/v4"
PROPOSAL_MODEL_INPUT_SCHEMA = "edara.proposal-model-input/v1"


HYPOTHESIS_CANDIDATE_SCHEMA = "edara.hypothesis-candidate/v1"


HYPOTHESIS_SET_SCHEMA = "edara.hypothesis-set/v1"


HYPOTHESIS_REVIEW_SCHEMA = "edara.hypothesis-review/v1"


METHOD_DESIGN_SCHEMA = "edara.method-design/v1"
METHOD_DOCUMENT_SCHEMA = "edara.method-design/v2"
METHOD_PREPARATION_SCHEMA = "edara.method-design/v3"


MINIMUM_EXPERIMENT_PLAN_SCHEMA = "edara.minimum-experiment-plan/v1"
COMPLETE_EXPERIMENT_PLAN_SCHEMA = "edara.minimum-experiment-plan/v2"
COMPLETE_PREPARATION_SCHEMA = "edara.minimum-experiment-plan/v3"
EXPERIMENT_PLAN_SCHEMA = "edara.experiment-plan/v1"
EXPERIMENT_PREPARATION_SCHEMA = "edara.experiment-plan/v2"


PROPOSAL_ISSUE_LEDGER_SCHEMA = "edara.proposal-issue-ledger/v1"
PROPOSAL_REVIEW_BUDGET_SCHEMA = "edara.proposal-review-budget/v1"
PROPOSAL_ADJUDICATION_SCHEMA = "edara.proposal-adjudication/v1"

# W06 keeps the v1 objects readable and records finite review decisions in a
# versioned envelope.  The additional fields are deliberately explicit: a
# changed issue message or output hash must still point at the same dispute and
# source StateRef, so it cannot silently restart the review budget.
PROPOSAL_ISSUE_LEDGER_V2_SCHEMA = "edara.proposal-issue-ledger/v2"
PROPOSAL_RESPONSE_SCHEMA = "edara.proposal-response/v1"
PROPOSAL_REVIEW_ROUND_SCHEMA = "edara.proposal-review-round/v1"
PROPOSAL_REVIEW_ROUND_V2_SCHEMA = "edara.proposal-review-round/v2"
PROPOSAL_REVIEW_BUDGET_V2_SCHEMA = "edara.proposal-review-budget/v2"
PROPOSAL_REVIEW_BUDGET_V3_SCHEMA = "edara.proposal-review-budget/v3"
PROPOSAL_ADJUDICATION_V2_SCHEMA = "edara.proposal-adjudication/v2"


PROPOSAL_REVISION_SCHEMA = "edara.proposal-revision/v1"


DIAGNOSTIC_EXECUTION_CARD_SCHEMA = "edara.diagnostic-execution-card/v1"
COMPLETE_EXECUTION_CARD_SCHEMA = "edara.diagnostic-execution-card/v2"


AGENT_PROPOSAL_PACKAGE_SCHEMA = "edara.agent-proposal-package/v1"


ZERO_SHA256 = "0" * 64


_IDENTIFIER = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


PROPOSAL_REVIEW_RULES: Mapping[str, Mapping[str, object]] = MappingProxyType(
    {
        "hypothesis_overclaim": MappingProxyType(
            {
                "failure_class": "overclaim",
                "required_action": "revise",
                "owner_path": "/hypothesis",
                "target_paths": (
                    "/hypothesis/observable_prediction",
                    "/hypothesis/scope",
                ),
            }
        ),
        "hypothesis_evidence_gap": MappingProxyType(
            {
                "failure_class": "evidence_gap",
                "required_action": "request_evidence",
                "owner_path": "/hypothesis",
                "target_paths": ("/hypothesis/unknowns",),
            }
        ),
        "hypothesis_unfalsifiable": MappingProxyType(
            {
                "failure_class": "experiment_unidentifiable",
                "required_action": "revise",
                "owner_path": "/hypothesis",
                "target_paths": (
                    "/hypothesis/falsification_rule",
                    "/hypothesis/observable_prediction",
                ),
            }
        ),
        "method_evidence_gap": MappingProxyType(
            {
                "failure_class": "evidence_gap",
                "required_action": "request_evidence",
                "owner_path": "/method",
                "target_paths": ("/method/excluded_complexity",),
            }
        ),
        "method_error": MappingProxyType(
            {
                "failure_class": "method_error",
                "required_action": "revise",
                "owner_path": "/method",
                "target_paths": (
                    "/method/baseline_difference",
                    "/method/formalism",
                    "/method/intervention_location",
                    "/method/mechanism",
                ),
            }
        ),
        "experiment_unidentifiable": MappingProxyType(
            {
                "failure_class": "experiment_unidentifiable",
                "required_action": "revise",
                "owner_path": "/experiment",
                "target_paths": (
                    "/experiment/baselines",
                    "/experiment/comparators",
                    "/experiment/control_variables",
                    "/experiment/dependent_variables",
                    "/experiment/independent_variables",
                    "/experiment/metrics",
                    "/experiment/stop_conditions",
                    "/experiment/success_rule",
                ),
            }
        ),
        "resource_acquisition_required": MappingProxyType(
            {
                "failure_class": "acquisition_required",
                "required_action": "acquisition_required",
                "owner_path": "/experiment",
                "target_paths": ("/experiment/assets",),
            }
        ),
        "execution_handoff_incomplete": MappingProxyType(
            {
                "failure_class": "experiment_unidentifiable",
                "required_action": "revise",
                "owner_path": "/experiment",
                "target_paths": (
                    "/experiment/assets",
                    "/experiment/procedures",
                    "/experiment/measurements",
                    "/experiment/resource_requirements",
                    "/experiment/expected_artifacts",
                    "/experiment/inconclusive_interpretation",
                ),
            }
        ),
        "hard_blocker": MappingProxyType(
            {
                "failure_class": "hard_blocker",
                "required_action": "hard_blocker",
                "owner_path": "/proposal",
                "target_paths": ("/hypothesis/scope",),
            }
        ),
    }
)


PROPOSAL_HYPOTHESIS_REVIEW_RULES = frozenset(
    {
        "hard_blocker",
        "hypothesis_evidence_gap",
        "hypothesis_overclaim",
        "hypothesis_unfalsifiable",
    }
)


def _exact(value: object, fields: set[str], context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ArtifactValidationError(f"{context} fields are invalid.")
    return value


TEXT_LIMIT = 4096
TEXT_ITEM_LIMIT = 2048
TEXT_LIST_LIMIT = 32
METHOD_DOCUMENT_LIMIT = 65536


def _text(value: object, context: str, *, limit: int = TEXT_LIMIT) -> str:
    if (
        not isinstance(value, str)
        or value != value.strip()
        or not value
        or len(value) > limit
        or any(ord(character) < 32 and character not in "\n\t" for character in value)
    ):
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _identifier(value: object, context: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _sha(value: object, context: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _bounded_integer(
    value: object,
    context: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ArtifactValidationError(f"{context} must be an integer.")
    if minimum is not None and value < minimum:
        raise ArtifactValidationError(f"{context} is below its minimum.")
    if maximum is not None and value > maximum:
        raise ArtifactValidationError(f"{context} is above its maximum.")
    return value


def _optional_sha(value: object, context: str) -> str | None:
    return None if value is None else _sha(value, context)


def _nonzero_sha(value: object, context: str) -> str:
    digest = _sha(value, context)
    if digest == ZERO_SHA256:
        raise ArtifactValidationError(f"{context} cannot be the zero sentinel.")
    return digest


def _texts(
    value: object,
    context: str,
    *,
    allow_empty: bool = False,
    maximum: int = TEXT_LIST_LIMIT,
) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum or (not allow_empty and not value):
        raise ArtifactValidationError(f"{context} is invalid.")
    result = [_text(item, context, limit=TEXT_ITEM_LIMIT) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return result


def _ids(value: object, context: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or len(value) > 64 or (not allow_empty and not value):
        raise ArtifactValidationError(f"{context} is invalid.")
    result = [_identifier(item, context) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return result


def _derived(prefix: str, body: Mapping[str, object]) -> str:
    return f"{prefix}-{hashlib.sha256(canonical_json_bytes(body)).hexdigest()}"


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _content_bound(
    value: Mapping[str, object], *, id_field: str, prefix: str
) -> dict[str, object]:
    body = {key: item for key, item in value.items() if key != id_field}
    if value[id_field] != _derived(prefix, body):
        raise ArtifactValidationError(f"{id_field} is not content-derived.")
    return dict(value)


def _state_ref(value: object, context: str) -> dict[str, object]:
    """Validate the serialized StateRef without importing StateStore."""
    raw = _exact(value, {"schema_version", "run_id", "sequence", "sha256"}, context)
    if raw["schema_version"] not in {"edara.state-ref/v1", "edara.agent-state-ref/v2"}:
        raise ArtifactValidationError(f"{context} schema is unsupported.")
    run_id = _text(raw["run_id"], f"{context} run ID", limit=256)
    sequence = raw["sequence"]
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        raise ArtifactValidationError(f"{context} sequence is invalid.")
    return {"schema_version": raw["schema_version"], "run_id": run_id,
            "sequence": sequence, "sha256": _sha(raw["sha256"], f"{context} hash")}


def _identity(value: object, context: str) -> dict[str, str]:
    raw = _exact(
        value,
        {"adapter_id", "model_id", "provider_endpoint_id"},
        context,
    )
    return {
        name: (_model_name if name == "model_id" else _identifier)(raw[name], f"{context} {name}")
        for name in ("adapter_id", "model_id", "provider_endpoint_id")
    }


def _require_independent_identity(
    first: Mapping[str, str], second: Mapping[str, str], context: str
) -> None:
    if first == second or first["model_id"] == second["model_id"]:
        raise ArtifactValidationError(f"{context} must be independent.")


def validate_proposal_role_identities(
    *,
    proposer_identity: object,
    reviewer_identity: object,
    evaluator_identity: object | None = None,
) -> dict[str, dict[str, str]]:
    """Validate proposer/reviewer independence and optional evaluator separation."""

    proposer = _identity(proposer_identity, "Proposal proposer identity")
    reviewer = _identity(reviewer_identity, "Proposal reviewer identity")
    _require_independent_identity(proposer, reviewer, "Proposal reviewer")
    identities = {"proposer": proposer, "reviewer": reviewer}
    if evaluator_identity is not None:
        evaluator = _identity(evaluator_identity, "Proposal evaluator identity")
        _require_independent_identity(evaluator, proposer, "Proposal evaluator identity")
        _require_independent_identity(evaluator, reviewer, "Proposal evaluator identity")
        identities["evaluator"] = evaluator
    return identities


def _review_rule(value: object, context: str) -> tuple[str, Mapping[str, object]]:
    rule_id = _identifier(value, f"{context} rule")
    rule = PROPOSAL_REVIEW_RULES.get(rule_id)
    if rule is None:
        raise ArtifactValidationError(f"{context} rule is unsupported.")
    return rule_id, rule


def validate_proposal_evidence_view(value: object) -> dict[str, object]:
    if isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-evidence-view/v5':
        from .proposal_evidence_v5 import validate
        return validate(value)
    native = isinstance(value, dict) and value.get('schema_version') in {
        PROPOSAL_EVIDENCE_VIEW_V2_SCHEMA,
        PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA,
    }
    open_questions = isinstance(value, dict) and value.get('schema_version') == PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA
    exploratory = isinstance(value, dict) and value.get('schema_version') == PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA
    state_fields = ({'source_state_ref', 'completion_ref'} if native else
                    ({'source_state_ref', 'basis_sha256', 'materials'} if exploratory else {'source_snapshot_sha256'}))
    if open_questions:
        state_fields |= {'evidence_status', 'open_questions', 'limitations'}
    raw = _exact(
        value,
        {
            "evidence",
            "evidence_prefix_verdict_sha256",
            "evidence_view_id",
            "schema_version",
        } | state_fields,
        "ProposalEvidenceView",
    )
    if raw["schema_version"] not in {
        PROPOSAL_EVIDENCE_VIEW_SCHEMA,
        PROPOSAL_EVIDENCE_VIEW_V2_SCHEMA,
        PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA,
        PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA,
    }:
        raise ArtifactValidationError("ProposalEvidenceView schema is unsupported.")
    if not isinstance(raw["evidence"], list) or (
        not exploratory and not open_questions and not raw["evidence"]
    ):
        raise ArtifactValidationError("ProposalEvidenceView requires active Evidence.")
    if open_questions:
        if raw.get('evidence_status') not in {'established', 'inconclusive'}:
            raise ArtifactValidationError('ProposalEvidenceView evidence status is invalid.')
        for field in ('open_questions', 'limitations'):
            values = raw.get(field)
            if not isinstance(values, list) or any(
                not isinstance(item, str) or not item.strip() for item in values
            ):
                raise ArtifactValidationError(
                    f'ProposalEvidenceView {field} is invalid.'
                )
        if raw['evidence_status'] == 'inconclusive' and not (raw['open_questions'] or raw['limitations']):
            raise ArtifactValidationError(
                'Inconclusive Proposal Evidence requires an explicit boundary.'
            )
        if raw['evidence_status'] == 'established' and (
                not raw['evidence'] or raw['open_questions']):
            raise ArtifactValidationError('Established Proposal Evidence requires evidence without open questions.')
    evidence = []
    for item in raw["evidence"]:
        row = _exact(
            item,
            {
                "artifact_sha256",
                "evidence_id",
                "evidence_sha256",
                "relation",
                "semantic_binding_sha256",
                "source_quote",
                "source_quote_sha256",
                "source_statement",
                "statement_sha256",
                "status",
                "target_atom_id",
            } | ({'evidence_ref', 'artifact_ref', 'statement_ref'} if native else set()),
            "Proposal Evidence entry",
        )
        if row["status"] != "active":
            raise ArtifactValidationError("ProposalEvidenceView cannot expose inactive Evidence.")
        relation = _identifier(row["relation"], "Proposal Evidence relation")
        if relation not in {"bounds", "contradicts", "extends", "supports"}:
            raise ArtifactValidationError("Proposal Evidence relation is invalid.")
        source_statement = _text(
            row["source_statement"], "Proposal Evidence source statement", limit=1200
        )
        source_quote = _text(
            row["source_quote"], "Proposal Evidence source quote", limit=100_000
        )
        quote_sha256 = _sha(
            row["source_quote_sha256"], "Proposal Evidence source quote hash"
        )
        if hashlib.sha256(source_quote.encode("utf-8")).hexdigest() != quote_sha256:
            raise ArtifactValidationError("Proposal Evidence source quote hash differs.")
        semantic_body = {
            "relation": relation,
            "target_atom_id": _identifier(
                row["target_atom_id"], "Proposal Evidence target atom"
            ),
            "source_statement": source_statement,
            "source_quote": source_quote,
            "source_quote_sha256": quote_sha256,
            "statement_sha256": _sha(
                row["statement_sha256"], "Proposal Evidence statement hash"
            ),
        }
        if row["semantic_binding_sha256"] != _digest(semantic_body):
            raise ArtifactValidationError("Proposal Evidence semantic binding differs.")
        evidence.append(
            {
                "evidence_id": _identifier(row["evidence_id"], "Proposal Evidence ID"),
                "evidence_sha256": _sha(row["evidence_sha256"], "Proposal Evidence hash"),
                "artifact_sha256": _sha(row["artifact_sha256"], "Proposal Evidence artifact"),
                **semantic_body,
                "semantic_binding_sha256": _sha(
                    row["semantic_binding_sha256"],
                    "Proposal Evidence semantic binding",
                ),
                "status": "active",
            }
        )
        if native:
            from .store_v2 import ObjectRef, StateRef
            state = StateRef.parse(raw['source_state_ref'])
            for name, kind, sha in (('evidence_ref','evidence',row['evidence_sha256']),
                    ('artifact_ref','research_artifact',row['artifact_sha256']),
                    ('statement_ref','research_artifact',row['statement_sha256'])):
                ref = ObjectRef.parse(row[name])
                if ref.run_id != state.run_id or ref.kind != kind or ref.sha256 != sha:
                    raise ArtifactValidationError('Native Proposal Evidence reference is cross-bound.')
                evidence[-1][name] = ref.as_dict()
    evidence.sort(key=lambda item: str(item["evidence_id"]))
    identities = [str(item["evidence_id"]) for item in evidence]
    if len(identities) != len(set(identities)):
        raise ArtifactValidationError("ProposalEvidenceView repeats Evidence.")
    normalized = {
        "schema_version": raw['schema_version'],
        "evidence_view_id": _identifier(raw["evidence_view_id"], "Proposal Evidence view ID"),
        "evidence_prefix_verdict_sha256": _sha(
            raw["evidence_prefix_verdict_sha256"],
            "Proposal Evidence prefix verdict",
        ),
        "evidence": evidence,
    }
    if native:
        from .store_v2 import ObjectRef, StateRef
        state = StateRef.parse(raw['source_state_ref'])
        completion = ObjectRef.parse(raw['completion_ref'])
        if completion.run_id != state.run_id or completion.kind != 'completion':
            raise ArtifactValidationError('Native Proposal view lacks its own run completion.')
        normalized.update(source_state_ref=state.as_dict(), completion_ref=completion.as_dict())
        if open_questions:
            normalized.update(
                evidence_status=raw['evidence_status'],
                open_questions=list(raw['open_questions']),
                limitations=list(raw['limitations']),
            )
    elif exploratory:
        from .store_v2 import StateRef
        state = StateRef.parse(raw['source_state_ref'])
        materials = raw['materials']
        if not isinstance(materials, list) or not materials:
            raise ArtifactValidationError('Exploratory Proposal view requires source materials.')
        normalized.update(source_state_ref=state.as_dict(), basis_sha256=_sha(raw['basis_sha256'], 'Exploration basis'),
                          materials=[dict(item) for item in materials])
    else:
        normalized['source_snapshot_sha256'] = _sha(raw['source_snapshot_sha256'], 'Proposal Evidence snapshot')
    return _content_bound(normalized, id_field="evidence_view_id", prefix="proposal-evidence")


def build_proposal_model_input(value: object) -> dict[str, object]:
    """Build the deterministic, model-facing projection of an Evidence view.

    The source view remains the canonical, reference-rich artifact.  This
    projection removes machine-only object references and makes the one common
    quote/statement equality explicit without changing either source string.
    """
    if isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-evidence-view/v5':
        from .proposal_evidence_v5 import model_input
        return model_input(value)
    view = validate_proposal_evidence_view(value)
    rows = []
    for item in view["evidence"]:
        same_quote = item["source_quote"] == item["source_statement"]
        need = {
            "bounds": "boundary_condition",
            "contradicts": "conflict_failure",
            "extends": "extension_transfer",
            "supports": "direct_validation",
        }[item["relation"]]
        row = {
            "evidence_id": item["evidence_id"],
            "need": need,
            "relation": item["relation"],
            "target_atom_id": item["target_atom_id"],
            "source_statement": item["source_statement"],
            "statement_sha256": item["statement_sha256"],
            "source_quote_sha256": item["source_quote_sha256"],
            "semantic_binding_sha256": item["semantic_binding_sha256"],
            "quote_is_statement": same_quote,
        }
        # Keep the exact canonical source text and mark the equality so the
        # model does not need a second copy to infer the binding.
        row["source_quote"] = item["source_quote"]
        rows.append(row)
    body = {
        "schema_version": PROPOSAL_MODEL_INPUT_SCHEMA,
        "source_evidence_view_sha256": _digest(view),
        "evidence_view_id": view["evidence_view_id"],
        "evidence_prefix_verdict_sha256": view["evidence_prefix_verdict_sha256"],
        "evidence": rows,
    }
    for field in ("evidence_status", "open_questions", "limitations"):
        if field in view:
            body[field] = view[field]
    return {**body, "projection_sha256": _digest(body)}


def build_proposal_evidence_entry(
    *, evidence: object, relation: object, statement: object
) -> dict[str, object]:
    """Project one active W11 source Evidence without model-authored semantics."""

    native = isinstance(evidence,dict) and evidence.get('schema_version') == 'edara.agent-evidence/v2'
    if native:
        from .evidence_state import validate_source_evidence
        source_evidence = validate_source_evidence(evidence)
    else:
        source_evidence = validate_evidence(evidence)
    source_relation = validate_evidence_relation(relation)
    source_statement = validate_evidence_statement(statement)
    relation_sha256 = _digest(source_relation)
    statement_sha256 = _digest(source_statement)
    if (
        (not native and (source_evidence["kind"] != "source"
                         or source_evidence["integrity_status"] != "verified"
                         or source_evidence["scientific_validity"] != "established"))
        or source_evidence["status"] != "active"
        or source_evidence["source_attempt"] is None
        or source_evidence["artifact"]["sha256"] != relation_sha256
    ):
        raise ArtifactValidationError(
            "Proposal Evidence requires active verified W11 source Evidence."
        )
    if (
        source_relation["status"] != "accepted"
        or source_relation["statement_sha256"] != statement_sha256
    ):
        raise ArtifactValidationError(
            "Proposal Evidence relation and statement are cross-bound."
        )
    semantic_body = {
        "relation": source_relation["relation"],
        "target_atom_id": source_relation["target_atom_id"],
        "source_statement": source_statement["statement"],
        "source_quote": source_statement["exact_quote"],
        "source_quote_sha256": source_statement["quote_sha256"],
        "statement_sha256": statement_sha256,
    }
    entry = {
        "evidence_id": source_evidence["evidence_id"],
        "evidence_sha256": _digest(source_evidence),
        "artifact_sha256": relation_sha256,
        **semantic_body,
        "semantic_binding_sha256": _digest(semantic_body),
        "status": "active",
    }
    if native:
        from .store_v2 import ObjectRef
        ref = ObjectRef(source_evidence['source_state_ref']['run_id'], 'evidence', source_evidence['schema_version'],
                        _digest(source_evidence),len(canonical_json_bytes(source_evidence)))
        if (source_evidence['bindings']['statement']['sha256'] != statement_sha256
                or source_evidence['target_atom_id'] != source_relation['target_atom_id']):
            raise ArtifactValidationError('Native Evidence and its relation sources differ.')
        entry.update(evidence_ref=ref.as_dict(),artifact_ref=source_evidence['artifact'],
                     statement_ref=source_evidence['bindings']['statement'])
    return entry


def _validated_evidence_sources(
    value: object,
    *,
    allow_empty: bool = False,
) -> list[Mapping[str, object]]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ArtifactValidationError("Proposal Evidence sources must be a non-empty list.")
    return [
        _exact(item, {"evidence", "relation", "statement"}, "Proposal Evidence source")
        for item in value
    ]


def build_proposal_evidence_view(
    *,
    source_snapshot_sha256: str,
    evidence_prefix_verdict: object,
    evidence_sources: object,
) -> dict[str, object]:
    prefix = validate_evidence_prefix_verdict(evidence_prefix_verdict)
    if prefix["status"] != "accepted" or prefix["reviewer_independent"] is not True:
        raise ArtifactValidationError(
            "ProposalEvidenceView requires an accepted independent Evidence prefix."
        )
    sources = _validated_evidence_sources(evidence_sources)
    body = {
        "schema_version": PROPOSAL_EVIDENCE_VIEW_SCHEMA,
        "source_snapshot_sha256": source_snapshot_sha256,
        "evidence_prefix_verdict_sha256": _digest(prefix),
        "evidence": sorted(
            (
                build_proposal_evidence_entry(
                    evidence=item["evidence"],
                    relation=item["relation"],
                    statement=item["statement"],
                )
                for item in sources
            ),
            key=lambda item: str(item["evidence_id"]),
        ),
    }
    return validate_proposal_evidence_view(
        {"evidence_view_id": _derived("proposal-evidence", body), **body}
    )


def build_native_proposal_evidence_view(*, source_state_ref, completion_ref,
                                        evidence_prefix_verdict, evidence_sources,
                                        open_questions=(), limitations=()):
    """Project native source references; eligibility is checked by the fixed-view gate."""
    prefix = validate_evidence_prefix_verdict(evidence_prefix_verdict)
    inconclusive = prefix['status'] == 'accepted_with_open_questions'
    if prefix['status'] not in {'accepted', 'accepted_with_open_questions'}:
        raise ArtifactValidationError('Native Proposal requires an accepted Evidence prefix.')
    if prefix['reviewer_independent'] is not True:
        raise ArtifactValidationError('Native Proposal requires an independent Evidence prefix.')
    if inconclusive and not (open_questions or limitations):
        raise ArtifactValidationError(
            'Inconclusive Proposal Evidence requires an explicit boundary.'
        )
    sources = _validated_evidence_sources(
        evidence_sources,
        allow_empty=inconclusive,
    )
    if any(item['evidence'].get('schema_version') != 'edara.agent-evidence/v2' for item in sources):
        raise ArtifactValidationError('Native Proposal cannot consume historical v1 Evidence.')
    body = dict(schema_version=PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA,
                source_state_ref=source_state_ref, completion_ref=completion_ref,
                evidence_prefix_verdict_sha256=_digest(prefix),
                evidence_status='inconclusive' if inconclusive else 'established',
                open_questions=list(open_questions), limitations=list(limitations),
                evidence=sorted((build_proposal_evidence_entry(**item) for item in sources),
                                key=lambda item: item['evidence_id']))
    return validate_proposal_evidence_view({'evidence_view_id': _derived('proposal-evidence', body), **body})


def validate_proposal_evidence_membership(
    evidence_ids: object,
    evidence_view: object,
    *,
    context: str = "Proposal artifact Evidence",
    allow_empty: bool = False,
) -> list[str]:
    """Validate that every referenced Evidence identity is active in the view."""

    view = validate_proposal_evidence_view(evidence_view)
    referenced = _ids(evidence_ids, context, allow_empty=allow_empty)
    active = {str(item["evidence_id"]) for item in view["evidence"]}
    missing = sorted(set(referenced) - active)
    if missing:
        raise ArtifactValidationError(
            f"{context} contains Evidence outside the bound active view."
        )
    return sorted(referenced)


def validate_proposal_evidence_binding(
    artifact: object,
    evidence_view: object,
    *,
    context: str = "Proposal artifact",
    evidence_ids_field: str | None = "evidence_ids",
    allow_empty: bool = False,
) -> dict[str, object]:
    """Validate an artifact's evidence-view hash and optional Evidence members."""

    if not isinstance(artifact, Mapping):
        raise ArtifactValidationError(f"{context} is invalid.")
    view = validate_proposal_evidence_view(evidence_view)
    binding = _sha(
        artifact.get("evidence_view_sha256"), f"{context} evidence view"
    )
    if binding != _digest(view):
        raise ArtifactValidationError(f"{context} evidence view is cross-bound.")
    if evidence_ids_field is not None:
        if evidence_ids_field not in artifact:
            raise ArtifactValidationError(f"{context} lacks Evidence identities.")
        validate_proposal_evidence_membership(
            artifact[evidence_ids_field],
            view,
            context=f"{context} Evidence",
            allow_empty=allow_empty,
        )
    return dict(artifact)


def validate_problem_anchor(value: object) -> dict[str, object]:
    if isinstance(value, dict) and value.get('schema_version') == 'edara.problem-anchor/v2':
        from .proposal_conditions import validate_anchor
        return validate_anchor(value)
    raw = _exact(
        value,
        {
            "anchor_id",
            "constraints",
            "evidence_view_sha256",
            "non_goals",
            "research_question",
            "research_scope_sha256",
            "schema_version",
            "success_conditions",
            "uncertainties",
        },
        "ProblemAnchor",
    )
    if raw["schema_version"] != PROBLEM_ANCHOR_SCHEMA:
        raise ArtifactValidationError("ProblemAnchor schema is unsupported.")
    normalized = {
        "schema_version": PROBLEM_ANCHOR_SCHEMA,
        "anchor_id": _identifier(raw["anchor_id"], "ProblemAnchor ID"),
        "research_scope_sha256": _sha(raw["research_scope_sha256"], "ProblemAnchor scope"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "ProblemAnchor evidence"),
        "research_question": _text(raw["research_question"], "ProblemAnchor question"),
        "constraints": _texts(raw["constraints"], "ProblemAnchor constraints"),
        "non_goals": _texts(raw["non_goals"], "ProblemAnchor non-goals"),
        "success_conditions": _texts(raw["success_conditions"], "ProblemAnchor success"),
        "uncertainties": _texts(raw["uncertainties"], "ProblemAnchor uncertainties", allow_empty=True),
    }
    return _content_bound(normalized, id_field="anchor_id", prefix="problem-anchor")


def build_problem_anchor(**fields: object) -> dict[str, object]:
    body = {"schema_version": PROBLEM_ANCHOR_SCHEMA, **fields}
    return validate_problem_anchor({"anchor_id": _derived("problem-anchor", body), **body})


def validate_hypothesis_candidate(value: object) -> dict[str, object]:
    if isinstance(value, dict) and value.get('schema_version') in {'edara.hypothesis-candidate/v2', 'edara.hypothesis-candidate/v3'}:
        from .proposal_conditions import validate_candidate
        return validate_candidate(value)
    raw = _exact(
        value,
        {
            "assumptions",
            "candidate_id",
            "derivation",
            "evidence_ids",
            "evidence_view_sha256",
            "falsification_rule",
            "intervention",
            "mechanism",
            "observable_prediction",
            "parent_candidate_id",
            "revision",
            "rival_explanation",
            "schema_version",
            "scope",
            "status",
            "trigger_reason",
            "unknowns",
        },
        "HypothesisCandidate",
    )
    if raw["schema_version"] != HYPOTHESIS_CANDIDATE_SCHEMA:
        raise ArtifactValidationError("HypothesisCandidate schema is unsupported.")
    revision = raw["revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ArtifactValidationError("HypothesisCandidate revision is invalid.")
    parent = raw["parent_candidate_id"]
    if parent is not None:
        parent = _identifier(parent, "HypothesisCandidate parent")
    if (revision == 1) != (parent is None):
        raise ArtifactValidationError("HypothesisCandidate lineage is invalid.")
    derivation = raw["derivation"]
    if derivation is not None:
        derivation = _exact(
            derivation,
            {"kind", "source_candidate_id", "source_candidate_sha256"},
            "HypothesisCandidate derivation",
        )
        if derivation["kind"] != "rival_of":
            raise ArtifactValidationError("HypothesisCandidate derivation kind is invalid.")
        derivation = {
            "kind": "rival_of",
            "source_candidate_id": _identifier(
                derivation["source_candidate_id"],
                "HypothesisCandidate derivation source",
            ),
            "source_candidate_sha256": _sha(
                derivation["source_candidate_sha256"],
                "HypothesisCandidate derivation source",
            ),
        }
        if (
            derivation["source_candidate_id"] == raw["candidate_id"]
            or derivation["source_candidate_sha256"]
            == hashlib.sha256(canonical_json_bytes(value)).hexdigest()
        ):
            raise ArtifactValidationError(
                "HypothesisCandidate cannot derive from itself."
            )
    if raw["status"] not in {"draft", "rejected", "revised", "selected"}:
        raise ArtifactValidationError("HypothesisCandidate status is invalid.")
    normalized = {
        "schema_version": HYPOTHESIS_CANDIDATE_SCHEMA,
        "candidate_id": _identifier(raw["candidate_id"], "HypothesisCandidate ID"),
        "revision": revision,
        "parent_candidate_id": parent,
        "derivation": derivation,
        "trigger_reason": _identifier(raw["trigger_reason"], "Hypothesis trigger"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "Hypothesis evidence view"),
        "evidence_ids": sorted(_ids(raw["evidence_ids"], "Hypothesis Evidence ID", allow_empty=True)),
        "mechanism": _text(raw["mechanism"], "Hypothesis mechanism"),
        "intervention": _text(raw["intervention"], "Hypothesis intervention"),
        "observable_prediction": _text(raw["observable_prediction"], "Hypothesis prediction"),
        "falsification_rule": _text(raw["falsification_rule"], "Hypothesis falsification"),
        "rival_explanation": _text(raw["rival_explanation"], "Hypothesis rival"),
        "scope": _text(raw["scope"], "Hypothesis scope"),
        "assumptions": _texts(raw["assumptions"], "Hypothesis assumptions", allow_empty=True),
        "unknowns": _texts(raw["unknowns"], "Hypothesis unknowns", allow_empty=True),
        "status": raw["status"],
    }
    return _content_bound(normalized, id_field="candidate_id", prefix="hypothesis")


def build_hypothesis_candidate(**fields: object) -> dict[str, object]:
    fields.setdefault("derivation", None)
    body = {"schema_version": HYPOTHESIS_CANDIDATE_SCHEMA, **fields}
    return validate_hypothesis_candidate(
        {"candidate_id": _derived("hypothesis", body), **body}
    )


_SEMANTIC_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "in",
        "is",
        "of",
        "on",
        "the",
        "to",
    }
)


_SEMANTIC_CANONICAL_TOKENS = {
    "applied": "apply",
    "applies": "apply",
    "applying": "apply",
    "caused": "cause",
    "causes": "cause",
    "causing": "cause",
    "increased": "increase",
    "increases": "increase",
    "increasing": "increase",
    "improved": "improve",
    "improves": "improve",
    "improving": "improve",
    "measured": "measure",
    "measures": "measure",
    "predicted": "predict",
    "predicts": "predict",
}


def _semantic_tokens(value: str) -> tuple[str, ...]:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    tokens = re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)
    return tuple(
        sorted(
            {
                _SEMANTIC_CANONICAL_TOKENS.get(token, token)
                for token in tokens
                if token not in _SEMANTIC_STOP_WORDS
            }
        )
    )


def _hypothesis_semantic_components(
    candidate: Mapping[str, object],
) -> dict[str, tuple[str, ...]]:
    return {
        field: _semantic_tokens(str(candidate[field]))
        for field in ("mechanism", "observable_prediction", "rival_explanation")
    }


def build_hypothesis_semantic_fingerprint(candidate: object) -> str:
    """Return a deterministic fingerprint for the hypothesis's scientific core."""

    normalized = validate_hypothesis_candidate(candidate)
    return _digest(_hypothesis_semantic_components(normalized))


def _validate_hypothesis_semantic_distinctness(
    candidates: Sequence[Mapping[str, object]],
) -> None:
    if len(candidates) < 2:
        return
    components = [_hypothesis_semantic_components(candidate) for candidate in candidates]
    if any(not values for item in components for values in item.values()):
        raise ArtifactValidationError(
            "HypothesisSet rival semantic core is filler or unverifiable."
        )
    for index, left in enumerate(components):
        left_core = (left["mechanism"], left["observable_prediction"])
        left_tokens = {
            (field, token) for field, values in left.items() for token in values
        }
        for right in components[index + 1 :]:
            right_core = (right["mechanism"], right["observable_prediction"])
            right_tokens = {
                (field, token) for field, values in right.items() for token in values
            }
            union = left_tokens | right_tokens
            similarity = len(left_tokens & right_tokens) / len(union)
            if left_core == right_core or similarity >= 0.8:
                raise ArtifactValidationError(
                    "HypothesisSet rivals are semantic duplicates."
                )


def validate_hypothesis_set(value: object) -> dict[str, object]:
    if isinstance(value, dict) and value.get('schema_version') in {'edara.hypothesis-set/v2', 'edara.hypothesis-set/v3'}:
        from .proposal_conditions import validate_set
        return validate_set(value)
    raw = _exact(
        value,
        {"candidates", "evidence_view_sha256", "hypothesis_set_id", "schema_version", "selected_candidate_id"},
        "HypothesisSet",
    )
    if raw["schema_version"] != HYPOTHESIS_SET_SCHEMA:
        raise ArtifactValidationError("HypothesisSet schema is unsupported.")
    if not isinstance(raw["candidates"], list) or not 1 <= len(raw["candidates"]) <= 3:
        raise ArtifactValidationError("HypothesisSet must contain one to three candidates.")
    candidates = [validate_hypothesis_candidate(item) for item in raw["candidates"]]
    ids = [str(item["candidate_id"]) for item in candidates]
    if len(ids) != len(set(ids)):
        raise ArtifactValidationError("HypothesisSet repeats candidates.")
    _validate_hypothesis_semantic_distinctness(candidates)
    evidence_view_sha256 = _sha(
        raw["evidence_view_sha256"], "HypothesisSet evidence"
    )
    for candidate in candidates:
        if candidate["evidence_view_sha256"] != evidence_view_sha256:
            raise ArtifactValidationError(
                "HypothesisSet candidates must share its Evidence view."
            )
        if candidate["parent_candidate_id"] in ids:
            raise ArtifactValidationError(
                "HypothesisSet rivals cannot be parent-child revisions."
            )
        derivation = candidate["derivation"]
        if derivation is not None:
            source = next(
                (
                    item
                    for item in candidates
                    if item["candidate_id"] == derivation["source_candidate_id"]
                ),
                None,
            )
            if source is not None and hashlib.sha256(
                canonical_json_bytes(source)
            ).hexdigest() != derivation["source_candidate_sha256"]:
                raise ArtifactValidationError(
                    "HypothesisSet rival derivation source hash differs."
                )
    selected = raw["selected_candidate_id"]
    if selected is not None and selected not in ids:
        raise ArtifactValidationError("HypothesisSet selected candidate is unknown.")
    if selected is not None:
        selected = _identifier(selected, "HypothesisSet selected candidate")
    marked_selected = [
        str(candidate["candidate_id"])
        for candidate in candidates
        if candidate["status"] == "selected"
    ]
    if (selected is None and marked_selected) or (
        selected is not None and marked_selected != [selected]
    ):
        raise ArtifactValidationError(
            "HypothesisSet selected candidate and candidate statuses differ."
        )
    normalized = {
        "schema_version": HYPOTHESIS_SET_SCHEMA,
        "hypothesis_set_id": _identifier(raw["hypothesis_set_id"], "HypothesisSet ID"),
        "evidence_view_sha256": evidence_view_sha256,
        "candidates": candidates,
        "selected_candidate_id": selected,
    }
    return _content_bound(normalized, id_field="hypothesis_set_id", prefix="hypothesis-set")


def build_hypothesis_set(**fields: object) -> dict[str, object]:
    body = {"schema_version": HYPOTHESIS_SET_SCHEMA, **fields}
    return validate_hypothesis_set(
        {"hypothesis_set_id": _derived("hypothesis-set", body), **body}
    )


def _review_issue(value: object) -> dict[str, object]:
    raw = _exact(value, {"evidence_ids", "failure_class", "message", "rule_id", "target_paths"}, "Hypothesis review issue")
    rule_id, rule = _review_rule(raw["rule_id"], "Hypothesis review issue")
    if rule_id not in PROPOSAL_HYPOTHESIS_REVIEW_RULES:
        raise ArtifactValidationError("Hypothesis review issue rule is outside this review.")
    failure = _identifier(raw["failure_class"], "Hypothesis review failure class")
    paths = _texts(raw["target_paths"], "Hypothesis review target paths")
    if failure != rule["failure_class"] or paths != list(rule["target_paths"]):
        raise ArtifactValidationError("Hypothesis review issue rule mapping is invalid.")
    return {
        "rule_id": rule_id,
        "failure_class": failure,
        "target_paths": paths,
        "evidence_ids": sorted(_ids(raw["evidence_ids"], "Hypothesis review Evidence", allow_empty=True)),
        "message": _text(raw["message"], "Hypothesis review message"),
    }


def validate_hypothesis_review(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_sha256",
            "evidence_view_sha256",
            "issues",
            "proposer_identity",
            "review_id",
            "reviewer_identity",
            "reviewer_receipt_sha256",
            "schema_version",
            "verdict",
        },
        "HypothesisReview",
    )
    if raw["schema_version"] != HYPOTHESIS_REVIEW_SCHEMA or raw["verdict"] not in {"accepted", "rejected", "revision_required"}:
        raise ArtifactValidationError("HypothesisReview schema or verdict is invalid.")
    identities = validate_proposal_role_identities(
        proposer_identity=raw["proposer_identity"],
        reviewer_identity=raw["reviewer_identity"],
    )
    proposer = identities["proposer"]
    reviewer = identities["reviewer"]
    if not isinstance(raw["issues"], list):
        raise ArtifactValidationError("HypothesisReview issues must be a list.")
    issues = [_review_issue(item) for item in raw["issues"]]
    if (raw["verdict"] == "accepted") != (not issues):
        raise ArtifactValidationError("HypothesisReview verdict and issues differ.")
    normalized = {
        "schema_version": HYPOTHESIS_REVIEW_SCHEMA,
        "review_id": _identifier(raw["review_id"], "HypothesisReview ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "HypothesisReview candidate"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "HypothesisReview evidence"),
        "proposer_identity": proposer,
        "reviewer_identity": reviewer,
        "reviewer_receipt_sha256": _nonzero_sha(
            raw["reviewer_receipt_sha256"], "Hypothesis reviewer receipt"
        ),
        "verdict": raw["verdict"],
        "issues": issues,
    }
    return _content_bound(normalized, id_field="review_id", prefix="hypothesis-review")


def build_hypothesis_review(**fields: object) -> dict[str, object]:
    body = {"schema_version": HYPOTHESIS_REVIEW_SCHEMA, **fields}
    return validate_hypothesis_review(
        {"review_id": _derived("hypothesis-review", body), **body}
    )


def validate_method_design(value: object) -> dict[str, object]:
    preparation = isinstance(value, dict) and value.get("schema_version") == METHOD_PREPARATION_SCHEMA
    raw = _exact(
        value,
        {
            "baseline_difference",
            "candidate_sha256",
            "evidence_ids",
            "evidence_view_sha256",
            "excluded_complexity",
            "formalism",
            "inputs",
            "intervention_location",
            "mechanism",
            "method_id",
            "outputs",
            "schema_version",
        } | ({"preparation_requirements"} if preparation else set()),
        "MethodDesign",
    )
    if raw["schema_version"] not in {METHOD_DESIGN_SCHEMA, METHOD_DOCUMENT_SCHEMA, METHOD_PREPARATION_SCHEMA}:
        raise ArtifactValidationError("MethodDesign schema is unsupported.")
    normalized = {
        "schema_version": raw["schema_version"],
        "method_id": _identifier(raw["method_id"], "MethodDesign ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "MethodDesign candidate"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "MethodDesign evidence view"),
        "evidence_ids": sorted(_ids(raw["evidence_ids"], "MethodDesign Evidence", allow_empty=True)),
        "mechanism": _text(raw["mechanism"], "MethodDesign mechanism",
            limit=METHOD_DOCUMENT_LIMIT if raw["schema_version"] != METHOD_DESIGN_SCHEMA else TEXT_LIMIT),
        "inputs": _texts(raw["inputs"], "MethodDesign inputs"),
        "outputs": _texts(raw["outputs"], "MethodDesign outputs"),
        "intervention_location": _text(raw["intervention_location"], "MethodDesign intervention",
            limit=METHOD_DOCUMENT_LIMIT if raw["schema_version"] != METHOD_DESIGN_SCHEMA else TEXT_LIMIT),
        "baseline_difference": _text(raw["baseline_difference"], "MethodDesign baseline difference",
            limit=METHOD_DOCUMENT_LIMIT if raw["schema_version"] != METHOD_DESIGN_SCHEMA else TEXT_LIMIT),
        # A complete algorithm/formula is a document, not a short description.
        "formalism": _text(raw["formalism"], "MethodDesign formalism", limit=METHOD_DOCUMENT_LIMIT),
        "excluded_complexity": _texts(raw["excluded_complexity"], "MethodDesign excluded complexity", allow_empty=True),
    }
    if preparation:
        from .preparation import requirement
        if not isinstance(raw["preparation_requirements"], list):
            raise ArtifactValidationError("Method preparation_requirements must explicitly be an array, including when empty.")
        from .store_v2 import StateStoreError
        try:
            normalized["preparation_requirements"] = [requirement(r) for r in raw["preparation_requirements"]]
        except StateStoreError as error:
            # This pure check validates generated fields, not persisted state.
            raise ArtifactValidationError(str(error)) from error
        if len({r["requirement_id"] for r in normalized["preparation_requirements"]}) != len(normalized["preparation_requirements"]):
            raise ArtifactValidationError("Method preparation requirement identities are duplicated.")
    return _content_bound(normalized, id_field="method_id", prefix="method-design")


def build_method_design(**fields: object) -> dict[str, object]:
    body = {"schema_version": METHOD_DESIGN_SCHEMA, **fields}
    return validate_method_design({"method_id": _derived("method-design", body), **body})


def _development_split(value: object, context: str) -> str:
    # The run's input/resource boundary and the independent design review decide
    # whether reserved evaluation data is actually used. Keyword matching here
    # rejected truthful statements such as "the test set is not used".
    return _text(value, context)


def validate_minimum_experiment_plan(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "ablations",
            "assets",
            "baselines",
            "candidate_sha256",
            "claim",
            "comparators",
            "control_variables",
            "dependent_variables",
            "development_split",
            "failure_interpretation",
            "independent_variables",
            "method_sha256",
            "metrics",
            "plan_id",
            "repetitions",
            "resource_budget",
            "schema_version",
            "seeds",
            "stop_conditions",
            "success_rule",
        },
        "MinimumExperimentPlan",
    )
    if raw["schema_version"] != MINIMUM_EXPERIMENT_PLAN_SCHEMA:
        raise ArtifactValidationError("MinimumExperimentPlan schema is unsupported.")
    repetitions = raw["repetitions"]
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or not 1 <= repetitions <= 64:
        raise ArtifactValidationError("MinimumExperimentPlan repetitions are invalid.")
    seeds = raw["seeds"]
    if not isinstance(seeds, list) or not seeds or len(seeds) > 16 or any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in seeds):
        raise ArtifactValidationError("MinimumExperimentPlan seeds are invalid.")
    if len(seeds) != len(set(seeds)):
        raise ArtifactValidationError("MinimumExperimentPlan repeats seeds.")
    normalized = {
        "schema_version": MINIMUM_EXPERIMENT_PLAN_SCHEMA,
        "plan_id": _identifier(raw["plan_id"], "MinimumExperimentPlan ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "MinimumExperimentPlan candidate"),
        "method_sha256": _sha(raw["method_sha256"], "MinimumExperimentPlan method"),
        "claim": _text(raw["claim"], "MinimumExperimentPlan claim"),
        "assets": _texts(raw["assets"], "MinimumExperimentPlan assets"),
        "development_split": _development_split(
            raw["development_split"], "MinimumExperimentPlan development split"
        ),
        "baselines": _texts(raw["baselines"], "MinimumExperimentPlan baselines"),
        "ablations": _texts(raw["ablations"], "MinimumExperimentPlan ablations"),
        "comparators": _texts(raw["comparators"], "MinimumExperimentPlan comparators"),
        "independent_variables": _texts(raw["independent_variables"], "MinimumExperimentPlan independent variables"),
        "dependent_variables": _texts(raw["dependent_variables"], "MinimumExperimentPlan dependent variables"),
        "control_variables": _texts(raw["control_variables"], "MinimumExperimentPlan control variables"),
        "metrics": _texts(raw["metrics"], "MinimumExperimentPlan metrics"),
        "seeds": list(seeds),
        "repetitions": repetitions,
        "resource_budget": _text(raw["resource_budget"], "MinimumExperimentPlan resources"),
        "success_rule": _text(raw["success_rule"], "MinimumExperimentPlan success rule"),
        "failure_interpretation": _text(raw["failure_interpretation"], "MinimumExperimentPlan failure interpretation"),
        "stop_conditions": _texts(raw["stop_conditions"], "MinimumExperimentPlan stop conditions"),
    }
    return _content_bound(normalized, id_field="plan_id", prefix="minimum-experiment")


def build_minimum_experiment_plan(**fields: object) -> dict[str, object]:
    body = {"schema_version": MINIMUM_EXPERIMENT_PLAN_SCHEMA, **fields}
    return validate_minimum_experiment_plan(
        {"plan_id": _derived("minimum-experiment", body), **body}
    )


def _complete_asset(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"asset_id", "role", "origin", "identity", "version", "locator", "expected_sha256", "required"},
        "Experiment asset",
    )
    if raw["role"] not in {"dataset", "model", "code", "evaluator", "dependency", "input"}:
        raise ArtifactValidationError("Experiment asset role is invalid.")
    if raw["origin"] not in {"local", "public_https", "github", "huggingface", "generated"}:
        raise ArtifactValidationError("Experiment asset origin is invalid.")
    if type(raw["required"]) is not bool:
        raise ArtifactValidationError("Experiment asset required flag is invalid.")
    locator = None if raw["locator"] is None else _text(raw["locator"], "Experiment asset locator", limit=8192)
    version = None if raw["version"] is None else _text(raw["version"], "Experiment asset version", limit=512)
    expected = _optional_sha(raw["expected_sha256"], "Experiment asset hash")
    if raw["origin"] == "generated" and locator is not None:
        raise ArtifactValidationError("Generated experiment assets cannot have a download locator.")
    if raw["origin"] in {"public_https", "github", "huggingface"} and locator is None:
        raise ArtifactValidationError("Downloadable experiment assets require a locator.")
    if raw["origin"] in {"github", "huggingface"} and version is None:
        raise ArtifactValidationError("Repository experiment assets require a frozen version.")
    return {
        "asset_id": _identifier(raw["asset_id"], "Experiment asset ID"),
        "role": raw["role"],
        "origin": raw["origin"],
        "identity": _text(raw["identity"], "Experiment asset identity"),
        "version": version,
        "locator": locator,
        "expected_sha256": expected,
        "required": raw["required"],
    }


def _complete_procedure(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"step_id", "operation", "inputs", "procedure", "parameters", "outputs", "depends_on"},
        "Experiment procedure",
    )
    if not isinstance(raw["parameters"], list) or len(raw["parameters"]) > 32:
        raise ArtifactValidationError("Experiment procedure parameters are invalid.")
    parameters = []
    for item in raw["parameters"]:
        row = _exact(item, {"name", "value"}, "Experiment procedure parameter")
        parameters.append({
            "name": _text(row["name"], "Experiment procedure parameter name", limit=160),
            "value": _text(row["value"], "Experiment procedure parameter value"),
        })
    if len({item["name"] for item in parameters}) != len(parameters):
        raise ArtifactValidationError("Experiment procedure repeats a parameter.")
    procedure = _text(raw["procedure"], "Experiment procedure detail", limit=8192)
    if procedure.casefold() in {"tbd", "to be decided", "as appropriate", "determine later"}:
        raise ArtifactValidationError("Experiment procedure defers a scientific decision.")
    return {
        "step_id": _identifier(raw["step_id"], "Experiment procedure ID"),
        "operation": _text(raw["operation"], "Experiment procedure operation", limit=512),
        "inputs": _texts(raw["inputs"], "Experiment procedure inputs", allow_empty=True),
        "procedure": procedure,
        "parameters": parameters,
        "outputs": _texts(raw["outputs"], "Experiment procedure outputs", allow_empty=True),
        "depends_on": _ids(raw["depends_on"], "Experiment procedure dependency", allow_empty=True),
    }


def _complete_measurement(value: object) -> dict[str, object]:
    raw = _exact(value, {"metric", "definition", "inputs", "aggregation", "interpretation"}, "Experiment measurement")
    return {
        "metric": _text(raw["metric"], "Experiment measurement metric"),
        "definition": _text(raw["definition"], "Experiment measurement definition", limit=8192),
        "inputs": _texts(raw["inputs"], "Experiment measurement inputs"),
        "aggregation": _text(raw["aggregation"], "Experiment measurement aggregation"),
        "interpretation": _text(raw["interpretation"], "Experiment measurement interpretation"),
    }


def _resource_requirement(value: object) -> dict[str, object]:
    raw = _exact(value, {"resource_type", "amount", "basis", "status"}, "Experiment resource requirement")
    if raw["resource_type"] not in {"cpu", "gpu", "memory", "vram", "disk", "duration"}:
        raise ArtifactValidationError("Experiment resource type is invalid.")
    if raw["status"] not in {"estimated", "verified"}:
        raise ArtifactValidationError("Experiment resource estimate status is invalid.")
    return {
        "resource_type": raw["resource_type"],
        "amount": _text(raw["amount"], "Experiment resource amount"),
        "basis": _text(raw["basis"], "Experiment resource basis"),
        "status": raw["status"],
    }


def validate_complete_experiment_plan(value: object) -> dict[str, object]:
    fields = {
        "analysis_plan",
        "ablations", "assets", "baselines", "candidate_sha256", "claim", "comparators",
        "control_variables", "dependent_variables", "development_split", "expected_artifacts",
        "experiment_kind", "failure_interpretation", "inconclusive_interpretation",
        "independent_variables", "measurements", "method_sha256", "metrics", "non_goals",
        "plan_id", "procedures", "repetitions", "research_question", "resource_requirements",
        "schema_version", "seeds", "stop_conditions", "success_rule",
    }
    optional_fields = set()
    if isinstance(value, Mapping):
        optional_fields |= ({'execution_target'} if 'execution_target' in value else set())
        optional_fields |= ({'subject_api'} if 'subject_api' in value else set())
    if optional_fields and optional_fields != {'execution_target', 'subject_api'}:
        raise ArtifactValidationError('CompleteExperimentPlan execution target fields are incomplete.')
    fields |= optional_fields
    raw = _exact(value, fields, "CompleteExperimentPlan")
    from .api_analysis import validate_plan
    analysis_plan = validate_plan(raw['analysis_plan'])
    if raw["schema_version"] != COMPLETE_EXPERIMENT_PLAN_SCHEMA:
        raise ArtifactValidationError("CompleteExperimentPlan schema is unsupported.")
    if raw["experiment_kind"] not in {"exploratory", "validation", "full"}:
        raise ArtifactValidationError("CompleteExperimentPlan kind is invalid.")
    if 'execution_target' in raw:
        if raw['execution_target'] not in {'local_code', 'subject_api'}:
            raise ArtifactValidationError('CompleteExperimentPlan execution target is invalid.')
        if raw['execution_target'] == 'subject_api':
            from .subject_api import validate_subject_experiment
            subject_api = validate_subject_experiment(raw.get('subject_api'))
            if subject_api['repetitions'] != raw['repetitions']:
                raise ArtifactValidationError('Subject API repetitions differ from the experiment plan.')
            if subject_api['metrics'] != raw['metrics']:
                raise ArtifactValidationError('Subject API metrics differ from the experiment plan.')
            if subject_api['stop_conditions'] != raw['stop_conditions']:
                raise ArtifactValidationError('Subject API stop conditions differ from the experiment plan.')
        elif raw.get('subject_api') is not None:
            raise ArtifactValidationError('Local code execution cannot carry a subject API section.')
    repetitions = raw["repetitions"]
    seeds = raw["seeds"]
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or not 1 <= repetitions <= 64:
        raise ArtifactValidationError("CompleteExperimentPlan repetitions must be an integer from 1 to 64.")
    if not isinstance(seeds, list) or not seeds or len(seeds) > 16 or any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in seeds) or len(seeds) != len(set(seeds)):
        raise ArtifactValidationError(
            "CompleteExperimentPlan seeds must contain 1 to 16 unique nonnegative integers."
        )
    if not isinstance(raw["assets"], list) or not raw["assets"] or len(raw["assets"]) > 64:
        raise ArtifactValidationError("CompleteExperimentPlan assets are invalid.")
    assets = [_complete_asset(item) for item in raw["assets"]]
    if len({item["asset_id"] for item in assets}) != len(assets):
        raise ArtifactValidationError("CompleteExperimentPlan repeats an asset.")
    if not isinstance(raw["procedures"], list) or not raw["procedures"] or len(raw["procedures"]) > 64:
        raise ArtifactValidationError("CompleteExperimentPlan procedures are invalid.")
    procedures = [_complete_procedure(item) for item in raw["procedures"]]
    prior_steps: set[str] = set()
    for item in procedures:
        if item["step_id"] in prior_steps or not set(item["depends_on"]) <= prior_steps:
            raise ArtifactValidationError("Experiment procedures must depend only on earlier unique steps.")
        prior_steps.add(str(item["step_id"]))
    if not isinstance(raw["measurements"], list) or not raw["measurements"]:
        raise ArtifactValidationError("CompleteExperimentPlan measurements are invalid.")
    measurements = [_complete_measurement(item) for item in raw["measurements"]]
    metrics = _texts(raw["metrics"], "CompleteExperimentPlan metrics")
    if {item["metric"] for item in measurements} != set(metrics):
        raise ArtifactValidationError("Experiment measurements must define every metric exactly once.")
    if not isinstance(raw["resource_requirements"], list) or not raw["resource_requirements"]:
        raise ArtifactValidationError("CompleteExperimentPlan resource requirements are invalid.")
    requirements = [_resource_requirement(item) for item in raw["resource_requirements"]]
    if len({item["resource_type"] for item in requirements}) != len(requirements):
        raise ArtifactValidationError("CompleteExperimentPlan repeats a resource requirement.")
    if not isinstance(raw["expected_artifacts"], list) or not raw["expected_artifacts"]:
        raise ArtifactValidationError("CompleteExperimentPlan expected artifacts are invalid.")
    artifacts = []
    for item in raw["expected_artifacts"]:
        row = _exact(item, {"artifact_id", "produced_by", "contents"}, "Expected experiment artifact")
        produced_by = _identifier(row["produced_by"], "Expected artifact producer")
        if produced_by not in prior_steps:
            raise ArtifactValidationError("Expected artifact references an unknown procedure.")
        artifacts.append({
            "artifact_id": _identifier(row["artifact_id"], "Expected artifact ID"),
            "produced_by": produced_by,
            "contents": _text(row["contents"], "Expected artifact contents"),
        })
    if len({item["artifact_id"] for item in artifacts}) != len(artifacts):
        raise ArtifactValidationError("CompleteExperimentPlan repeats an expected artifact.")
    normalized = {
        "schema_version": COMPLETE_EXPERIMENT_PLAN_SCHEMA,
        "analysis_plan": analysis_plan,
        "plan_id": _identifier(raw["plan_id"], "CompleteExperimentPlan ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "CompleteExperimentPlan candidate"),
        "method_sha256": _sha(raw["method_sha256"], "CompleteExperimentPlan method"),
        "experiment_kind": raw["experiment_kind"],
        "research_question": _text(raw["research_question"], "CompleteExperimentPlan question"),
        "non_goals": _texts(raw["non_goals"], "CompleteExperimentPlan non-goals", allow_empty=True),
        "claim": _text(raw["claim"], "CompleteExperimentPlan claim"),
        "assets": assets,
        "development_split": _development_split(raw["development_split"], "CompleteExperimentPlan development split"),
        "baselines": _texts(raw["baselines"], "CompleteExperimentPlan baselines", allow_empty=raw["experiment_kind"] == "exploratory"),
        "ablations": _texts(raw["ablations"], "CompleteExperimentPlan ablations", allow_empty=True),
        "comparators": _texts(raw["comparators"], "CompleteExperimentPlan comparators", allow_empty=raw["experiment_kind"] == "exploratory"),
        "independent_variables": _texts(raw["independent_variables"], "CompleteExperimentPlan independent variables"),
        "dependent_variables": _texts(raw["dependent_variables"], "CompleteExperimentPlan dependent variables"),
        "control_variables": _texts(raw["control_variables"], "CompleteExperimentPlan control variables", allow_empty=True),
        "procedures": procedures,
        "metrics": metrics,
        "measurements": measurements,
        "seeds": list(seeds),
        "repetitions": repetitions,
        "resource_requirements": requirements,
        "success_rule": _text(raw["success_rule"], "CompleteExperimentPlan success rule"),
        "failure_interpretation": _text(raw["failure_interpretation"], "CompleteExperimentPlan failure interpretation"),
        "inconclusive_interpretation": _text(raw["inconclusive_interpretation"], "CompleteExperimentPlan inconclusive interpretation"),
        "stop_conditions": _texts(raw["stop_conditions"], "CompleteExperimentPlan stop conditions"),
        "expected_artifacts": artifacts,
    }
    if 'execution_target' in optional_fields:
        normalized['execution_target'] = raw['execution_target']
        if raw['execution_target'] == 'subject_api':
            normalized['subject_api'] = subject_api
            normalized['analysis_plan'] = analysis_plan
    return _content_bound(normalized, id_field="plan_id", prefix="complete-experiment")


def build_complete_experiment_plan(**fields: object) -> dict[str, object]:
    body = {"schema_version": COMPLETE_PREPARATION_SCHEMA if "preparation_requirements" in fields else COMPLETE_EXPERIMENT_PLAN_SCHEMA, **fields}
    return validate_experiment_plan({"plan_id": _derived("complete-experiment", body), **body})


def validate_experiment_plan_v1(value: object) -> dict[str, object]:
    """Validate the generic experiment design contract while retaining v1/v2 readers."""
    if not isinstance(value, Mapping):
        raise ArtifactValidationError("ExperimentPlan must be an object.")
    required = {
        "schema_version", "plan_id", "candidate_sha256", "method_sha256",
        "experiment_scope", "scope_reason", "upgrade_conditions",
        "source_state_ref", "scope_state_ref_sha256", "policy_view_sha256",
    }
    if not required <= set(value):
        raise ArtifactValidationError("ExperimentPlan scope binding is incomplete.")
    if value.get("schema_version") != EXPERIMENT_PLAN_SCHEMA:
        raise ArtifactValidationError("ExperimentPlan schema is unsupported.")
    scope = _text(value["experiment_scope"], "ExperimentPlan experiment scope", limit=2048)
    if scope not in {"exploratory", "complete"}:
        raise ArtifactValidationError("ExperimentPlan experiment scope is invalid.")
    reason = _text(value["scope_reason"], "ExperimentPlan scope reason", limit=4096)
    upgrade_conditions = _texts(
        value["upgrade_conditions"], "ExperimentPlan upgrade conditions",
        allow_empty=scope == "complete",
    )
    source_state_ref = _state_ref(value["source_state_ref"], "ExperimentPlan source StateRef")
    scope_state_ref_sha256 = _sha(value["scope_state_ref_sha256"], "ExperimentPlan scope StateRef")
    policy_view_sha256 = _sha(value["policy_view_sha256"], "ExperimentPlan Policy view")
    body = dict(value); body["schema_version"] = COMPLETE_EXPERIMENT_PLAN_SCHEMA
    for key in ("experiment_scope", "scope_reason", "upgrade_conditions",
                "source_state_ref", "scope_state_ref_sha256", "policy_view_sha256"):
        body.pop(key, None)
    generic_plan_id = body["plan_id"]
    body["plan_id"] = _derived("complete-experiment", {k: v for k, v in body.items() if k != "plan_id"})
    complete = validate_complete_experiment_plan(body)
    normalized = dict(complete)
    normalized.update(
        plan_id=generic_plan_id, schema_version=EXPERIMENT_PLAN_SCHEMA,
        experiment_scope=scope, scope_reason=reason,
        upgrade_conditions=upgrade_conditions,
        source_state_ref=source_state_ref,
        scope_state_ref_sha256=scope_state_ref_sha256,
        policy_view_sha256=policy_view_sha256,
    )
    return _content_bound(normalized, id_field="plan_id", prefix="experiment-plan")


def build_experiment_plan(**fields: object) -> dict[str, object]:
    body = {"schema_version": EXPERIMENT_PREPARATION_SCHEMA if "preparation_requirements" in fields else EXPERIMENT_PLAN_SCHEMA, **fields}
    return validate_experiment_plan({"plan_id": _derived("experiment-plan", body), **body})


def validate_preparation_experiment(value):
    from .preparation import requirements
    from .store_v2 import StateStoreError
    try: declared=requirements(value.get('preparation_requirements'),experiment=True)
    except StateStoreError as error:raise ArtifactValidationError(str(error)) from error
    old={k:v for k,v in value.items() if k not in {'plan_id','preparation_requirements'}}
    old['schema_version']=EXPERIMENT_PLAN_SCHEMA
    old['plan_id']=_derived('experiment-plan',old)
    validate_experiment_plan_v1(old)
    return _content_bound(dict(value,preparation_requirements=declared),id_field='plan_id',prefix='experiment-plan')


def validate_complete_preparation_experiment(value):
    from .preparation import requirements
    from .store_v2 import StateStoreError
    try: declared=requirements(value.get('preparation_requirements'),experiment=True)
    except StateStoreError as error:raise ArtifactValidationError(str(error)) from error
    old={k:v for k,v in value.items() if k not in {'plan_id','preparation_requirements'}}
    old['schema_version']=COMPLETE_EXPERIMENT_PLAN_SCHEMA
    old['plan_id']=_derived('complete-experiment',old)
    validate_complete_experiment_plan(old)
    return _content_bound(dict(value,preparation_requirements=declared),id_field='plan_id',prefix='complete-experiment')


def validate_experiment_plan(value: object) -> dict[str, object]:
    if isinstance(value, dict) and value.get('schema_version') in {'edara.research-proposal-plan/v1', 'edara.research-proposal-plan/v2'}:
        from .proposal_delivery import validate_plan
        return validate_plan(value)
    if isinstance(value, Mapping) and value.get('schema_version') == COMPLETE_PREPARATION_SCHEMA:
        return validate_complete_preparation_experiment(value)
    if isinstance(value, Mapping) and value.get('schema_version') == EXPERIMENT_PREPARATION_SCHEMA:
        return validate_preparation_experiment(value)
    if isinstance(value, Mapping) and value.get("schema_version") == EXPERIMENT_PLAN_SCHEMA:
        return validate_experiment_plan_v1(value)
    if isinstance(value, Mapping) and value.get("schema_version") == COMPLETE_EXPERIMENT_PLAN_SCHEMA:
        return validate_complete_experiment_plan(value)
    return validate_minimum_experiment_plan(value)


def build_proposal_issue(
    *,
    rule_id: str,
    failure_class: str,
    owner_path: str,
    target_paths: Sequence[str],
    evidence_ids: Sequence[str],
    candidate_sha256: str,
    message: str,
    required_action: str,
) -> dict[str, object]:
    normalized_rule_id, rule = _review_rule(rule_id, "Proposal issue")
    normalized_targets = _texts(list(target_paths), "Proposal issue targets")
    normalized_owner = _text(owner_path, "Proposal issue owner", limit=512)
    if (
        failure_class != rule["failure_class"]
        or required_action != rule["required_action"]
        or normalized_owner != rule["owner_path"]
        or normalized_targets != list(rule["target_paths"])
    ):
        raise ArtifactValidationError("Proposal issue rule mapping is invalid.")
    body = {
        "rule_id": normalized_rule_id,
        "failure_class": failure_class,
        "owner_path": normalized_owner,
        "target_paths": normalized_targets,
        "evidence_ids": sorted(_ids(list(evidence_ids), "Proposal issue Evidence", allow_empty=True)),
        "candidate_sha256": _sha(candidate_sha256, "Proposal issue candidate"),
        "message": _text(message, "Proposal issue message"),
        "required_action": required_action,
        "status": "open",
    }
    if not body["owner_path"].startswith("/") or any(not item.startswith("/") or ".." in item for item in body["target_paths"]):
        raise ArtifactValidationError("Proposal issue paths are unsafe.")
    return {"issue_id": _derived("proposal-issue", body), **body}


def build_proposal_issue_from_finding(
    finding: object,
    *,
    candidate_sha256: str,
    allowed_rules: Sequence[str] | None = None,
) -> dict[str, object]:
    """Map a reviewer finding through the immutable code-owned rule table."""

    if isinstance(finding, dict) and 'criterion_id' in finding:
        from .proposal_rubrics_review import build_issue
        return build_issue(finding, candidate_sha256=candidate_sha256, allowed_rules=allowed_rules)

    raw = _exact(
        finding,
        {"evidence_ids", "message", "rule_id"},
        "Proposal reviewer finding",
    )
    rule_id, rule = _review_rule(raw["rule_id"], "Proposal reviewer finding")
    if allowed_rules is not None:
        allowed = {
            _identifier(item, "Proposal reviewer allowed rule") for item in allowed_rules
        }
        if rule_id not in allowed:
            raise ArtifactValidationError(
                "Proposal reviewer finding is outside this review."
            )
    return build_proposal_issue(
        rule_id=rule_id,
        failure_class=str(rule["failure_class"]),
        owner_path=str(rule["owner_path"]),
        target_paths=list(rule["target_paths"]),
        evidence_ids=_ids(
            raw["evidence_ids"], "Proposal reviewer finding Evidence", allow_empty=True
        ),
        candidate_sha256=candidate_sha256,
        message=_text(raw["message"], "Proposal reviewer finding message"),
        required_action=str(rule["required_action"]),
    )


def _issue(value: object) -> dict[str, object]:
    if isinstance(value, dict) and 'criterion_id' in value:
        from .proposal_rubrics_review import validate_issue
        return validate_issue(value)
    raw = _exact(
        value,
        {"candidate_sha256", "evidence_ids", "failure_class", "issue_id", "message", "owner_path", "required_action", "rule_id", "status", "target_paths"},
        "Proposal issue",
    )
    if raw["status"] not in {"open", "resolved", "superseded"}:
        raise ArtifactValidationError("Proposal issue state is invalid.")
    rule_id, rule = _review_rule(raw["rule_id"], "Proposal issue")
    owner_path = _text(raw["owner_path"], "Proposal issue owner", limit=512)
    target_paths = _texts(raw["target_paths"], "Proposal issue targets")
    if (
        raw["failure_class"] != rule["failure_class"]
        or raw["required_action"] != rule["required_action"]
        or owner_path != rule["owner_path"]
        or target_paths != list(rule["target_paths"])
    ):
        raise ArtifactValidationError("Proposal issue rule mapping is invalid.")
    body = {
        "rule_id": rule_id,
        "failure_class": raw["failure_class"],
        "owner_path": owner_path,
        "target_paths": target_paths,
        "evidence_ids": sorted(_ids(raw["evidence_ids"], "Proposal issue Evidence", allow_empty=True)),
        "candidate_sha256": _sha(raw["candidate_sha256"], "Proposal issue candidate"),
        "message": _text(raw["message"], "Proposal issue message"),
        "required_action": raw["required_action"],
        "status": raw["status"],
    }
    if not body["owner_path"].startswith("/") or any(not item.startswith("/") or ".." in item for item in body["target_paths"]):
        raise ArtifactValidationError("Proposal issue paths are unsafe.")
    expected = _derived("proposal-issue", {**body, "status": "open"})
    if raw["issue_id"] != expected:
        raise ArtifactValidationError("Proposal issue ID is not stable.")
    return {"issue_id": expected, **body}


def validate_proposal_issue_ledger(value: object) -> dict[str, object]:
    if isinstance(value, dict) and value.get('schema_version') == 'edara.proposal-issue-ledger/v3':
        from .proposal_rubrics_review import validate_ledger
        return validate_ledger(value)
    raw = _exact(
        value,
        {
            "candidate_sha256",
            "issues",
            "ledger_id",
            "proposer_identity",
            "review_sha256",
            "reviewer_identity",
            "reviewer_receipt_sha256",
            "schema_version",
        },
        "ProposalIssueLedger",
    )
    if raw["schema_version"] != PROPOSAL_ISSUE_LEDGER_SCHEMA:
        raise ArtifactValidationError("ProposalIssueLedger schema is unsupported.")
    identities = validate_proposal_role_identities(
        proposer_identity=raw["proposer_identity"],
        reviewer_identity=raw["reviewer_identity"],
    )
    proposer = identities["proposer"]
    reviewer = identities["reviewer"]
    if not isinstance(raw["issues"], list):
        raise ArtifactValidationError("ProposalIssueLedger issues must be a list.")
    issues = [_issue(item) for item in raw["issues"]]
    ids = [str(item["issue_id"]) for item in issues]
    if len(ids) != len(set(ids)):
        raise ArtifactValidationError("ProposalIssueLedger repeats issues.")
    normalized = {
        "schema_version": PROPOSAL_ISSUE_LEDGER_SCHEMA,
        "ledger_id": _identifier(raw["ledger_id"], "ProposalIssueLedger ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "ProposalIssueLedger candidate"),
        "review_sha256": _sha(raw["review_sha256"], "ProposalIssueLedger review"),
        "proposer_identity": proposer,
        "reviewer_identity": reviewer,
        "reviewer_receipt_sha256": _nonzero_sha(
            raw["reviewer_receipt_sha256"], "Proposal ledger reviewer receipt"
        ),
        "issues": sorted(issues, key=lambda item: str(item["issue_id"])),
    }
    return _content_bound(normalized, id_field="ledger_id", prefix="proposal-ledger")


def build_proposal_issue_ledger(**fields: object) -> dict[str, object]:
    raw_issues = fields.get("issues")
    if not isinstance(raw_issues, list):
        raise ArtifactValidationError("ProposalIssueLedger issues must be a list.")
    # The validator canonicalizes issue order.  Derive the ledger identity from
    # that same representation so a Reviewer may return independent findings
    # in any order without creating an impossible content ID.
    issues = sorted((_issue(item) for item in raw_issues), key=lambda item: str(item["issue_id"]))
    body = {
        "schema_version": PROPOSAL_ISSUE_LEDGER_SCHEMA,
        **fields,
        "issues": issues,
    }
    return validate_proposal_issue_ledger(
        {"ledger_id": _derived("proposal-ledger", body), **body}
    )


def validate_proposal_review_budget(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_sha256",
            "design_review_round",
            "hypothesis_review_sha256",
            "issue_delta",
            "issue_fingerprints",
            "ledger_sha256",
            "new_issue_count",
            "open_issue_count",
            "previous_budget_sha256",
            "previous_open_issue_count",
            "resolved_issue_count",
            "review_budget_id",
            "reviewer_receipt_sha256",
            "revision_budget_exhausted",
            "schema_version",
        },
        "ProposalReviewBudget",
    )
    if raw["schema_version"] != PROPOSAL_REVIEW_BUDGET_SCHEMA:
        raise ArtifactValidationError("ProposalReviewBudget schema is unsupported.")
    previous = _sha(
        raw["previous_budget_sha256"], "ProposalReviewBudget previous budget"
    )
    round_number = _bounded_integer(
        raw["design_review_round"],
        "ProposalReviewBudget design review round",
        minimum=1,
        maximum=16,
    )
    if previous == ZERO_SHA256 and round_number != 1:
        raise ArtifactValidationError(
            "ProposalReviewBudget first review must be round one."
        )
    if previous != ZERO_SHA256 and round_number == 1:
        raise ArtifactValidationError(
            "ProposalReviewBudget successor cannot restart at round one."
        )
    previous_open = _bounded_integer(
        raw["previous_open_issue_count"],
        "ProposalReviewBudget previous open issue count",
        minimum=0,
        maximum=64,
    )
    open_count = _bounded_integer(
        raw["open_issue_count"],
        "ProposalReviewBudget open issue count",
        minimum=0,
        maximum=64,
    )
    resolved_count = _bounded_integer(
        raw["resolved_issue_count"],
        "ProposalReviewBudget resolved issue count",
        minimum=0,
        maximum=64,
    )
    new_count = _bounded_integer(
        raw["new_issue_count"],
        "ProposalReviewBudget new issue count",
        minimum=0,
        maximum=64,
    )
    delta = _bounded_integer(
        raw["issue_delta"],
        "ProposalReviewBudget issue delta",
        minimum=-64,
        maximum=64,
    )
    if delta != open_count - previous_open:
        raise ArtifactValidationError("ProposalReviewBudget issue delta is invalid.")
    if previous == ZERO_SHA256 and previous_open != 0:
        raise ArtifactValidationError(
            "ProposalReviewBudget first review cannot have prior open issues."
        )
    if not isinstance(raw["revision_budget_exhausted"], bool):
        raise ArtifactValidationError(
            "ProposalReviewBudget exhaustion flag must be boolean."
        )
    if not isinstance(raw["issue_fingerprints"], list):
        raise ArtifactValidationError(
            "ProposalReviewBudget issue fingerprints must be a list."
        )
    fingerprints = sorted(
        {
            _sha(item, "ProposalReviewBudget issue fingerprint")
            for item in raw["issue_fingerprints"]
        }
    )
    normalized = {
        "schema_version": PROPOSAL_REVIEW_BUDGET_SCHEMA,
        "review_budget_id": _identifier(
            raw["review_budget_id"], "ProposalReviewBudget ID"
        ),
        "previous_budget_sha256": previous,
        "candidate_sha256": _sha(
            raw["candidate_sha256"], "ProposalReviewBudget candidate"
        ),
        "hypothesis_review_sha256": _sha(
            raw["hypothesis_review_sha256"],
            "ProposalReviewBudget hypothesis review",
        ),
        "design_review_round": round_number,
        "ledger_sha256": _sha(raw["ledger_sha256"], "ProposalReviewBudget ledger"),
        "reviewer_receipt_sha256": _nonzero_sha(
            raw["reviewer_receipt_sha256"],
            "ProposalReviewBudget reviewer receipt",
        ),
        "issue_fingerprints": fingerprints,
        "previous_open_issue_count": previous_open,
        "open_issue_count": open_count,
        "resolved_issue_count": resolved_count,
        "new_issue_count": new_count,
        "issue_delta": delta,
        "revision_budget_exhausted": raw["revision_budget_exhausted"],
    }
    return _content_bound(
        normalized,
        id_field="review_budget_id",
        prefix="proposal-review-budget",
    )


def build_proposal_review_budget(**fields: object) -> dict[str, object]:
    body = {"schema_version": PROPOSAL_REVIEW_BUDGET_SCHEMA, **fields}
    return validate_proposal_review_budget(
        {"review_budget_id": _derived("proposal-review-budget", body), **body}
    )


def validate_proposal_adjudication(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "adjudication_id",
            "candidate_sha256",
            "decision",
            "diagnostic_experiment_sha256",
            "experiment_plan_sha256",
            "issue_fingerprints",
            "ledger_sha256",
            "limitations",
            "method_sha256",
            "reason_code",
            "review_budget_sha256",
            "reviewer_identity",
            "reviewer_receipt_sha256",
            "schema_version",
        },
        "ProposalAdjudication",
    )
    if raw["schema_version"] != PROPOSAL_ADJUDICATION_SCHEMA:
        raise ArtifactValidationError("ProposalAdjudication schema is unsupported.")
    decision = str(raw["decision"])
    if decision not in {"accept_limited", "resource_pending", "stop_to_paper", "hard_block"}:
        raise ArtifactValidationError("ProposalAdjudication decision is invalid.")
    diagnostic = _sha(
        raw["diagnostic_experiment_sha256"],
        "ProposalAdjudication diagnostic experiment",
    )
    if decision in {"accept_limited", "resource_pending"} and diagnostic == ZERO_SHA256:
        raise ArtifactValidationError(
            "ProposalAdjudication execution route requires a diagnostic experiment."
        )
    if decision in {"stop_to_paper", "hard_block"} and diagnostic != ZERO_SHA256:
        raise ArtifactValidationError(
            "ProposalAdjudication terminal route cannot bind an execution experiment."
        )
    fingerprints = sorted(
        {
            _sha(item, "ProposalAdjudication issue fingerprint")
            for item in raw["issue_fingerprints"]
        }
    )
    limitations = _texts(
        raw["limitations"],
        "ProposalAdjudication limitations",
        allow_empty=decision in {"stop_to_paper", "hard_block"},
        maximum=64,
    )
    reason = str(raw["reason_code"])
    normalized = {
        "schema_version": PROPOSAL_ADJUDICATION_SCHEMA,
        "adjudication_id": _identifier(
            raw["adjudication_id"], "ProposalAdjudication ID"
        ),
        "candidate_sha256": _sha(
            raw["candidate_sha256"], "ProposalAdjudication candidate"
        ),
        "method_sha256": _sha(
            raw["method_sha256"], "ProposalAdjudication method"
        ),
        "experiment_plan_sha256": _sha(
            raw["experiment_plan_sha256"], "ProposalAdjudication experiment"
        ),
        "diagnostic_experiment_sha256": diagnostic,
        "ledger_sha256": _sha(
            raw["ledger_sha256"], "ProposalAdjudication ledger"
        ),
        "review_budget_sha256": _nonzero_sha(
            raw["review_budget_sha256"], "ProposalAdjudication review budget"
        ),
        "decision": decision,
        "reason_code": _identifier(reason, "ProposalAdjudication reason"),
        "issue_fingerprints": fingerprints,
        "limitations": limitations,
        "reviewer_identity": _identity(
            raw["reviewer_identity"], "ProposalAdjudication reviewer identity"
        ),
        "reviewer_receipt_sha256": _nonzero_sha(
            raw["reviewer_receipt_sha256"],
            "ProposalAdjudication reviewer receipt",
        ),
    }
    return _content_bound(
        normalized,
        id_field="adjudication_id",
        prefix="proposal-adjudication",
    )


def build_proposal_adjudication(**fields: object) -> dict[str, object]:
    body = {"schema_version": PROPOSAL_ADJUDICATION_SCHEMA, **fields}
    return validate_proposal_adjudication(
        {"adjudication_id": _derived("proposal-adjudication", body), **body}
    )


W06_PURPOSES = frozenset({"exploration", "verification", "explanation", "writing"})
W06_VALIDITIES = frozenset({"confirmed", "contested", "unverified"})
W06_DISPOSITIONS = frozenset({"fixed", "rebutted", "limit", "experiment", "pending"})
W06_RESPONSE_KINDS = frozenset({"fixed", "rebutted", "limit", "experiment"})


def _w06_state_ref(value: object, context: str) -> dict[str, object]:
    # Import lazily: proposal contracts are loaded while the StateStore codecs
    # are assembled, and importing store_v2 at module load would create a cycle.
    from .store_v2 import StateRef
    try:
        return StateRef.parse(value).as_dict()
    except Exception as error:
        raise ArtifactValidationError(f"{context} is invalid.") from error


def w06_dispute_fingerprint(
    *,
    rule_id: object,
    failure_class: object,
    owner_path: object,
    target_paths: object,
    purpose: object,
) -> str:
    """Identify a dispute without binding mutable prose or artifact hashes."""

    if purpose not in W06_PURPOSES:
        raise ArtifactValidationError("W06 dispute purpose is invalid.")
    return _digest({
        "rule_id": _identifier(rule_id, "W06 dispute rule"),
        "failure_class": _identifier(failure_class, "W06 dispute failure class"),
        "owner_path": _text(owner_path, "W06 dispute owner path", limit=512),
        "target_paths": _texts(target_paths, "W06 dispute target paths"),
        "purpose": purpose,
    })


def _w06_issue(value: object, *, purpose: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ArtifactValidationError("W06 issue is invalid.")
    required = {
        "issue_id", "dispute_fingerprint", "rule_id", "failure_class",
        "owner_path", "target_paths", "validity", "disposition", "blocking",
        "basis", "impact", "minimum_resolution",
    }
    if not required <= set(value):
        raise ArtifactValidationError("W06 issue fields are incomplete.")
    issue = dict(value)
    issue_id = _identifier(issue["issue_id"], "W06 issue ID")
    fingerprint = _sha(issue["dispute_fingerprint"], "W06 dispute fingerprint")
    expected_fingerprint = w06_dispute_fingerprint(
        rule_id=issue["rule_id"],
        failure_class=issue["failure_class"],
        owner_path=issue["owner_path"],
        target_paths=issue["target_paths"],
        purpose=purpose,
    )
    if fingerprint != expected_fingerprint:
        raise ArtifactValidationError("W06 dispute fingerprint is not stable.")
    if issue["validity"] not in W06_VALIDITIES:
        raise ArtifactValidationError("W06 issue validity is invalid.")
    if issue["disposition"] not in W06_DISPOSITIONS:
        raise ArtifactValidationError("W06 issue disposition is invalid.")
    if not isinstance(issue["blocking"], bool):
        raise ArtifactValidationError("W06 issue blocking flag is invalid.")
    result = {
        "issue_id": issue_id,
        "dispute_fingerprint": fingerprint,
        "rule_id": _identifier(issue["rule_id"], "W06 issue rule"),
        "failure_class": _identifier(issue["failure_class"], "W06 issue failure class"),
        "owner_path": _text(issue["owner_path"], "W06 issue owner path", limit=512),
        "target_paths": _texts(issue["target_paths"], "W06 issue target paths"),
        "validity": str(issue["validity"]),
        "disposition": str(issue["disposition"]),
        "blocking": issue["blocking"],
        "basis": _text(issue["basis"], "W06 issue basis", limit=8192),
        "impact": _text(issue["impact"], "W06 issue impact", limit=8192),
        "minimum_resolution": _text(issue["minimum_resolution"], "W06 issue minimum resolution", limit=8192),
    }
    expected = _derived("proposal-w06-issue", {k: result[k] for k in result if k != "issue_id"})
    if issue_id != expected:
        raise ArtifactValidationError("W06 issue ID is not stable.")
    return {"issue_id": expected, **{k: result[k] for k in result if k != "issue_id"}}


def validate_proposal_issue_ledger_v2(value: object) -> dict[str, object]:
    raw = _exact(value, {
        "schema_version", "ledger_id", "candidate_sha256", "review_sha256",
        "proposer_identity", "reviewer_identity", "reviewer_receipt_sha256",
        "source_state_ref", "purpose", "user_constraints", "review_scope",
        "issues", "dispute_fingerprints",
    }, "ProposalIssueLedger v2")
    if raw["schema_version"] != PROPOSAL_ISSUE_LEDGER_V2_SCHEMA:
        raise ArtifactValidationError("ProposalIssueLedger v2 schema is unsupported.")
    if raw["purpose"] not in W06_PURPOSES:
        raise ArtifactValidationError("Proposal review purpose is invalid.")
    identities = validate_proposal_role_identities(
        proposer_identity=raw["proposer_identity"], reviewer_identity=raw["reviewer_identity"])
    if not isinstance(raw["issues"], list):
        raise ArtifactValidationError("W06 issue ledger issues must be a list.")
    issues = sorted((_w06_issue(item, purpose=raw["purpose"]) for item in raw["issues"]),
                    key=lambda item: item["issue_id"])
    fingerprints = sorted({_sha(item, "W06 dispute fingerprint") for item in raw["dispute_fingerprints"]})
    actual = sorted(item["dispute_fingerprint"] for item in issues)
    if fingerprints != actual:
        raise ArtifactValidationError("W06 ledger dispute fingerprints differ from its issues.")
    normalized = {
        "schema_version": PROPOSAL_ISSUE_LEDGER_V2_SCHEMA,
        "ledger_id": _identifier(raw["ledger_id"], "W06 ledger ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "W06 ledger candidate"),
        "review_sha256": _sha(raw["review_sha256"], "W06 ledger review"),
        "proposer_identity": identities["proposer"],
        "reviewer_identity": identities["reviewer"],
        "reviewer_receipt_sha256": _nonzero_sha(raw["reviewer_receipt_sha256"], "W06 reviewer receipt"),
        "source_state_ref": _w06_state_ref(raw["source_state_ref"], "W06 ledger source StateRef"),
        "purpose": raw["purpose"],
        "user_constraints": _texts(raw["user_constraints"], "W06 user constraints", allow_empty=True, maximum=64),
        "review_scope": _texts(raw["review_scope"], "W06 review scope", allow_empty=False, maximum=64),
        "issues": issues,
        "dispute_fingerprints": fingerprints,
    }
    return _content_bound(normalized, id_field="ledger_id", prefix="proposal-w06-ledger")


def build_proposal_issue_ledger_v2(**fields: object) -> dict[str, object]:
    raw_issues = fields.get("issues")
    if not isinstance(raw_issues, list):
        raise ArtifactValidationError("W06 issue ledger issues must be a list.")
    purpose = fields.get("purpose")
    if purpose not in W06_PURPOSES:
        raise ArtifactValidationError("W06 review purpose is invalid.")
    issues = sorted((_w06_issue(item, purpose=purpose) for item in raw_issues),
                    key=lambda item: item["issue_id"])
    body = {"schema_version": PROPOSAL_ISSUE_LEDGER_V2_SCHEMA, **fields,
            "issues": issues,
            "dispute_fingerprints": sorted(fields.get("dispute_fingerprints", []))}
    return validate_proposal_issue_ledger_v2({"ledger_id": _derived("proposal-w06-ledger", body), **body})


def validate_proposal_response_v1(value: object) -> dict[str, object]:
    raw = _exact(value, {
        "schema_version", "response_id", "ledger_sha256", "issue_id",
        "dispute_fingerprint", "response_kind", "rationale", "evidence_refs",
        "revision_sha256", "source_state_ref",
    }, "ProposalResponse v1")
    if raw["schema_version"] != PROPOSAL_RESPONSE_SCHEMA:
        raise ArtifactValidationError("ProposalResponse schema is unsupported.")
    kind = str(raw["response_kind"])
    if kind not in W06_RESPONSE_KINDS:
        raise ArtifactValidationError("ProposalResponse kind is invalid.")
    evidence_refs = sorted({_sha(item, "ProposalResponse Evidence") for item in raw["evidence_refs"]})
    revision = _sha(raw["revision_sha256"], "ProposalResponse revision")
    if kind == "fixed" and revision == ZERO_SHA256:
        raise ArtifactValidationError("A fixed ProposalResponse requires its revision.")
    if kind == "rebutted" and not evidence_refs:
        raise ArtifactValidationError("A rebutted ProposalResponse requires Evidence.")
    normalized = {
        "schema_version": PROPOSAL_RESPONSE_SCHEMA,
        "response_id": _identifier(raw["response_id"], "ProposalResponse ID"),
        "ledger_sha256": _sha(raw["ledger_sha256"], "ProposalResponse ledger"),
        "issue_id": _identifier(raw["issue_id"], "ProposalResponse issue"),
        "dispute_fingerprint": _sha(raw["dispute_fingerprint"], "ProposalResponse dispute"),
        "response_kind": kind,
        "rationale": _text(raw["rationale"], "ProposalResponse rationale", limit=8192),
        "evidence_refs": evidence_refs,
        "revision_sha256": revision,
        "source_state_ref": _w06_state_ref(raw["source_state_ref"], "ProposalResponse source StateRef"),
    }
    return _content_bound(normalized, id_field="response_id", prefix="proposal-w06-response")


def build_proposal_response_v1(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": PROPOSAL_RESPONSE_SCHEMA,
        **fields,
        "evidence_refs": sorted(set(fields.get("evidence_refs", []))),
    }
    return validate_proposal_response_v1({
        "response_id": _derived("proposal-w06-response", body),
        **body,
    })


def validate_proposal_review_round_v1(value: object) -> dict[str, object]:
    development = isinstance(value, dict) and value.get("schema_version") == PROPOSAL_REVIEW_ROUND_V2_SCHEMA
    raw = _exact(value, {
        "schema_version", "round_id", "review_ledger_sha256", "response_sha256s",
        "candidate_sha256", "purpose", "user_constraints", "review_scope",
        "dispute_fingerprints", "source_state_ref", "round_number",
        "cumulative_budget", "revision_sha256", "reviewer_receipt_sha256",
    } | ({"work_policy"} if development else set()), "ProposalReviewRound")
    if raw["schema_version"] != (PROPOSAL_REVIEW_ROUND_V2_SCHEMA if development else PROPOSAL_REVIEW_ROUND_SCHEMA):
        raise ArtifactValidationError("ProposalReviewRound schema is unsupported.")
    if development:
        from .research_work_policy import FULL_POLICY
        if raw["work_policy"] != FULL_POLICY:
            raise ArtifactValidationError("Continuing scientific rounds require the bound full-input work policy.")
    if raw["purpose"] not in W06_PURPOSES:
        raise ArtifactValidationError("ProposalReviewRound purpose is invalid.")
    responses = sorted({_nonzero_sha(item, "ProposalReviewRound response")
                        for item in raw["response_sha256s"]})
    if not responses:
        raise ArtifactValidationError("ProposalReviewRound requires responses.")
    fingerprints = sorted({_sha(item, "ProposalReviewRound dispute")
                           for item in raw["dispute_fingerprints"]})
    if not fingerprints:
        raise ArtifactValidationError("ProposalReviewRound requires disputes.")
    round_number = _bounded_integer(raw["round_number"], "ProposalReviewRound number",
                                    minimum=1, maximum=None if development else 3)
    cumulative = _bounded_integer(raw["cumulative_budget"],
                                  "ProposalReviewRound cumulative budget",
                                  minimum=1, maximum=None if development else 3)
    if cumulative != round_number:
        raise ArtifactValidationError("ProposalReviewRound cumulative budget differs from its round.")
    normalized = {
        "schema_version": raw["schema_version"],
        **({"work_policy": raw["work_policy"]} if development else {}),
        "round_id": _identifier(raw["round_id"], "ProposalReviewRound ID"),
        "review_ledger_sha256": _nonzero_sha(raw["review_ledger_sha256"],
                                             "ProposalReviewRound ledger"),
        "response_sha256s": responses,
        "candidate_sha256": _sha(raw["candidate_sha256"], "ProposalReviewRound candidate"),
        "purpose": raw["purpose"],
        "user_constraints": _texts(raw["user_constraints"], "ProposalReviewRound constraints",
                                   allow_empty=True, maximum=64),
        "review_scope": _texts(raw["review_scope"], "ProposalReviewRound scope",
                               allow_empty=False, maximum=64),
        "dispute_fingerprints": fingerprints,
        "source_state_ref": _w06_state_ref(raw["source_state_ref"],
                                           "ProposalReviewRound source StateRef"),
        "round_number": round_number,
        "cumulative_budget": cumulative,
        "revision_sha256": _sha(raw["revision_sha256"], "ProposalReviewRound revision"),
        "reviewer_receipt_sha256": _nonzero_sha(raw["reviewer_receipt_sha256"],
                                                "ProposalReviewRound reviewer receipt"),
    }
    return _content_bound(normalized, id_field="round_id", prefix="proposal-w06-round")


def build_proposal_review_round_v1(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": PROPOSAL_REVIEW_ROUND_V2_SCHEMA if fields.get("work_policy") else PROPOSAL_REVIEW_ROUND_SCHEMA,
        **fields,
        "response_sha256s": sorted(set(fields.get("response_sha256s", []))),
        "dispute_fingerprints": sorted(set(fields.get("dispute_fingerprints", []))),
    }
    return validate_proposal_review_round_v1({
        "round_id": _derived("proposal-w06-round", body),
        **body,
    })


def validate_proposal_review_budget_v2(value: object) -> dict[str, object]:
    development = isinstance(value, dict) and value.get("schema_version") == PROPOSAL_REVIEW_BUDGET_V3_SCHEMA
    raw = _exact(value, {
        "schema_version", "review_budget_id", "previous_budget_sha256",
        "candidate_sha256", "purpose", "user_constraints", "source_state_ref",
        "dispute_fingerprint", "round_sha256", "paired_round",
        "reviewer_response_count", "cumulative_budget", "ledger_sha256",
        "reviewer_receipt_sha256", "reopen_fact_sha256",
    } | ({"work_policy"} if development else set()), "ProposalReviewBudget")
    if raw["schema_version"] != (PROPOSAL_REVIEW_BUDGET_V3_SCHEMA if development else PROPOSAL_REVIEW_BUDGET_V2_SCHEMA):
        raise ArtifactValidationError("ProposalReviewBudget v2 schema is unsupported.")
    if development:
        from .research_work_policy import FULL_POLICY
        if raw["work_policy"] != FULL_POLICY:
            raise ArtifactValidationError("Continuing scientific rounds require the bound full-input work policy.")
    if raw["purpose"] not in W06_PURPOSES:
        raise ArtifactValidationError("W06 review purpose is invalid.")
    round_number = _bounded_integer(raw["paired_round"], "W06 paired review round",
                                    minimum=1, maximum=None if development else 3)
    response_count = _bounded_integer(raw["reviewer_response_count"],
                                      "W06 response count", minimum=1, maximum=64)
    cumulative = _bounded_integer(raw["cumulative_budget"],
                                  "W06 cumulative budget", minimum=1, maximum=None if development else 3)
    if cumulative != round_number:
        raise ArtifactValidationError("W06 cumulative budget differs from its paired round.")
    previous = _sha(raw["previous_budget_sha256"], "W06 previous budget")
    reopen = _sha(raw["reopen_fact_sha256"], "W06 reopen fact")
    if previous == ZERO_SHA256 and round_number != 1:
        raise ArtifactValidationError("W06 first review must be round one.")
    if previous != ZERO_SHA256 and round_number == 1:
        raise ArtifactValidationError("W06 successor cannot restart its review budget.")
    normalized = {
        "schema_version": raw["schema_version"],
        **({"work_policy": raw["work_policy"]} if development else {}),
        "review_budget_id": _identifier(raw["review_budget_id"], "W06 review budget ID"),
        "previous_budget_sha256": previous,
        "candidate_sha256": _sha(raw["candidate_sha256"], "W06 budget candidate"),
        "purpose": raw["purpose"],
        "user_constraints": _texts(raw["user_constraints"], "W06 budget constraints",
                                   allow_empty=True, maximum=64),
        "source_state_ref": _w06_state_ref(raw["source_state_ref"], "W06 budget source StateRef"),
        "dispute_fingerprint": _sha(raw["dispute_fingerprint"], "W06 budget dispute"),
        "round_sha256": _nonzero_sha(raw["round_sha256"], "W06 budget round"),
        "paired_round": round_number,
        "reviewer_response_count": response_count,
        "cumulative_budget": cumulative,
        "ledger_sha256": _sha(raw["ledger_sha256"], "W06 budget ledger"),
        "reviewer_receipt_sha256": _nonzero_sha(raw["reviewer_receipt_sha256"],
                                                "W06 budget receipt"),
        "reopen_fact_sha256": reopen,
    }
    return _content_bound(normalized, id_field="review_budget_id",
                          prefix="proposal-w06-budget")


def build_proposal_review_budget_v2(**fields: object) -> dict[str, object]:
    body = {"schema_version": PROPOSAL_REVIEW_BUDGET_V3_SCHEMA if fields.get("work_policy") else PROPOSAL_REVIEW_BUDGET_V2_SCHEMA, **fields}
    return validate_proposal_review_budget_v2({
        "review_budget_id": _derived("proposal-w06-budget", body),
        **body,
    })


def validate_proposal_adjudication_v2(value: object) -> dict[str, object]:
    raw = _exact(value, {
        "schema_version", "adjudication_id", "candidate_sha256", "method_sha256",
        "experiment_plan_sha256", "diagnostic_experiment_sha256", "ledger_sha256",
        "review_budget_sha256s", "decision", "reason_code", "issue_fingerprints",
        "limitations", "allowed_use", "source_state_ref", "evidence_view_sha256",
        "reopen_fact_sha256", "reviewer_identity", "reviewer_receipt_sha256",
    }, "ProposalAdjudication v2")
    if raw["schema_version"] != PROPOSAL_ADJUDICATION_V2_SCHEMA:
        raise ArtifactValidationError("ProposalAdjudication v2 schema is unsupported.")
    decision = str(raw["decision"])
    if decision not in {"accept_limited", "resource_pending", "stop_to_paper", "hard_block"}:
        raise ArtifactValidationError("W06 adjudication decision is invalid.")
    allowed_use = raw["allowed_use"]
    expected_use = "exploratory_experiment" if decision == "accept_limited" else "none"
    if allowed_use != expected_use:
        raise ArtifactValidationError("W06 adjudication allowed use is invalid.")
    diagnostic = _sha(raw["diagnostic_experiment_sha256"], "W06 diagnostic experiment")
    if decision in {"accept_limited", "resource_pending"} and diagnostic == ZERO_SHA256:
        raise ArtifactValidationError("W06 execution disposition requires a diagnostic experiment.")
    if decision in {"stop_to_paper", "hard_block"} and diagnostic != ZERO_SHA256:
        raise ArtifactValidationError("W06 terminal disposition cannot bind an execution experiment.")
    limitations = _texts(raw["limitations"], "W06 adjudication limitations",
                         allow_empty=True, maximum=64)
    if decision == "accept_limited" and not limitations:
        raise ArtifactValidationError("accept_limited requires limitations.")
    budgets = sorted({_nonzero_sha(item, "W06 adjudication review budget")
                      for item in raw["review_budget_sha256s"]})
    if not budgets:
        raise ArtifactValidationError("W06 adjudication requires its review budgets.")
    normalized = {
        "schema_version": PROPOSAL_ADJUDICATION_V2_SCHEMA,
        "adjudication_id": _identifier(raw["adjudication_id"], "W06 adjudication ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "W06 candidate"),
        "method_sha256": _sha(raw["method_sha256"], "W06 method"),
        "experiment_plan_sha256": _sha(raw["experiment_plan_sha256"], "W06 experiment plan"),
        "diagnostic_experiment_sha256": diagnostic,
        "ledger_sha256": _sha(raw["ledger_sha256"], "W06 ledger"),
        "review_budget_sha256s": budgets,
        "decision": decision,
        "reason_code": _identifier(raw["reason_code"], "W06 adjudication reason"),
        "issue_fingerprints": sorted({_sha(item, "W06 adjudication fingerprint") for item in raw["issue_fingerprints"]}),
        "limitations": limitations,
        "allowed_use": allowed_use,
        "source_state_ref": _w06_state_ref(raw["source_state_ref"], "W06 adjudication source StateRef"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "W06 adjudication evidence view"),
        "reopen_fact_sha256": _sha(raw["reopen_fact_sha256"], "W06 adjudication reopen fact"),
        "reviewer_identity": _identity(raw["reviewer_identity"], "W06 adjudication reviewer"),
        "reviewer_receipt_sha256": _nonzero_sha(raw["reviewer_receipt_sha256"], "W06 adjudication receipt"),
    }
    return _content_bound(normalized, id_field="adjudication_id", prefix="proposal-w06-adjudication")


def build_proposal_adjudication_v2(**fields: object) -> dict[str, object]:
    body = {"schema_version": PROPOSAL_ADJUDICATION_V2_SCHEMA, **fields,
            "issue_fingerprints": sorted(fields.get("issue_fingerprints", [])),
            "review_budget_sha256s": sorted(set(fields.get("review_budget_sha256s", [])))}
    return validate_proposal_adjudication_v2({"adjudication_id": _derived("proposal-w06-adjudication", body), **body})


def build_proposal_design_review_binding(
    *,
    proposer_identity: object,
    reviewer_identity: object,
    reviewer_receipt_sha256: str,
    issues: object,
    candidate: object,
    method: object,
    experiment_plan: object,
    evidence_view: object,
) -> str:
    """Hash the exact validated inputs and findings of a design review."""

    identities = validate_proposal_role_identities(
        proposer_identity=proposer_identity,
        reviewer_identity=reviewer_identity,
    )
    proposer = identities["proposer"]
    reviewer = identities["reviewer"]
    receipt_sha256 = _nonzero_sha(
        reviewer_receipt_sha256, "Proposal review reviewer receipt"
    )
    normalized_candidate = validate_hypothesis_candidate(candidate)
    normalized_method = validate_method_design(method)
    plan = validate_experiment_plan(experiment_plan)
    view = validate_proposal_evidence_view(evidence_view)
    if not isinstance(issues, list):
        raise ArtifactValidationError("Proposal review issues must be a list.")
    normalized_issues = sorted(
        (_issue(item) for item in issues), key=lambda item: str(item["issue_id"])
    )

    candidate_sha256 = _digest(normalized_candidate)
    method_sha256 = _digest(normalized_method)
    exploratory = (
        view["schema_version"] == PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA
        or (
            view["schema_version"] in {PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA, "edara.proposal-evidence-view/v5"}
            and view.get("evidence_status") == "inconclusive"
        )
    )
    validate_proposal_evidence_binding(
        normalized_candidate, view, context="Proposal review hypothesis", allow_empty=exploratory
    )
    validate_proposal_evidence_binding(
        normalized_method, view, context="Proposal review method", allow_empty=exploratory
    )
    if not set(normalized_method["evidence_ids"]) <= set(
        normalized_candidate["evidence_ids"]
    ):
        raise ArtifactValidationError("Proposal review method Evidence is cross-bound.")
    if normalized_method["candidate_sha256"] != candidate_sha256:
        raise ArtifactValidationError("Proposal review method candidate is cross-bound.")
    if (
        plan["candidate_sha256"] != candidate_sha256
        or plan["method_sha256"] != method_sha256
    ):
        raise ArtifactValidationError("Proposal review experiment is cross-bound.")
    for issue in normalized_issues:
        if issue["status"] != "open" or issue["candidate_sha256"] != candidate_sha256:
            raise ArtifactValidationError("Proposal review issue is cross-bound.")
        validate_proposal_evidence_membership(
            issue["evidence_ids"],
            view,
            context="Proposal review issue Evidence",
            allow_empty=True,
        )
    return _digest(
        {
            "proposer_identity": proposer,
            "reviewer_identity": reviewer,
            "reviewer_receipt_sha256": receipt_sha256,
            "issues": normalized_issues,
            "candidate_sha256": candidate_sha256,
            "method_sha256": method_sha256,
            "experiment_plan_sha256": _digest(plan),
            "evidence_view_sha256": _digest(view),
        }
    )


def validate_proposal_revision(value: object) -> dict[str, object]:
    from .exploration_design import REVISION_SCHEMA, validate_linked_revision
    if isinstance(value, Mapping) and value.get('schema_version') == REVISION_SCHEMA:
        return validate_linked_revision(value)
    raw = _exact(
        value,
        {"base_candidate_sha256", "base_experiment_sha256", "base_method_sha256", "issue_ids", "operations", "revision_id", "schema_version"},
        "ProposalRevision",
    )
    if raw["schema_version"] != PROPOSAL_REVISION_SCHEMA:
        raise ArtifactValidationError("ProposalRevision schema is unsupported.")
    if not isinstance(raw["operations"], list) or not raw["operations"] or len(raw["operations"]) > 32:
        raise ArtifactValidationError("ProposalRevision operations are invalid.")
    operations = []
    for item in raw["operations"]:
        row = _exact(item, {"path", "value"}, "ProposalRevision operation")
        path = _text(row["path"], "ProposalRevision path", limit=512)
        parts = path.split("/")[1:] if path.startswith("/") else []
        if (
            len(parts) != 2
            or parts[0] not in {"experiment", "hypothesis", "method"}
            or any(not part or part in {".", ".."} for part in parts)
            or any(
                part in {
                    "parent_candidate_id",
                    "revision",
                    "schema_version",
                    "status",
                    "trigger_reason",
                }
                or part.endswith("_id")
                or part.endswith("_ids")
                or part.endswith("_sha256")
                for part in parts[1:]
            )
        ):
            raise ArtifactValidationError("ProposalRevision path is forbidden.")
        if not isinstance(row["value"], (str, int, float, bool, list)) or row["value"] is None:
            raise ArtifactValidationError("ProposalRevision value is invalid.")
        if parts[-1] == "development_split":
            _development_split(row["value"], "ProposalRevision development split")
        operations.append({"path": path, "value": row["value"]})
    paths = [str(item["path"]) for item in operations]
    if len(paths) != len(set(paths)):
        raise ArtifactValidationError("ProposalRevision repeats a target path.")
    normalized = {
        "schema_version": PROPOSAL_REVISION_SCHEMA,
        "revision_id": _identifier(raw["revision_id"], "ProposalRevision ID"),
        "issue_ids": sorted(_ids(raw["issue_ids"], "ProposalRevision issue")),
        "base_candidate_sha256": _sha(raw["base_candidate_sha256"], "ProposalRevision candidate"),
        "base_method_sha256": _optional_sha(raw["base_method_sha256"], "ProposalRevision method"),
        "base_experiment_sha256": _optional_sha(raw["base_experiment_sha256"], "ProposalRevision experiment"),
        "operations": operations,
    }
    return _content_bound(normalized, id_field="revision_id", prefix="proposal-revision")


def build_proposal_revision(**fields: object) -> dict[str, object]:
    body = {"schema_version": PROPOSAL_REVISION_SCHEMA, **fields}
    return validate_proposal_revision(
        {"revision_id": _derived("proposal-revision", body), **body}
    )


def validate_diagnostic_execution_card(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"candidate_sha256", "card_id", "cells", "decision_rule", "development_split", "evidence_view_sha256", "expected_artifacts", "experiment_plan_sha256", "method_sha256", "observable", "schema_version", "seeds"},
        "DiagnosticExecutionCard",
    )
    if raw["schema_version"] != DIAGNOSTIC_EXECUTION_CARD_SCHEMA:
        raise ArtifactValidationError("DiagnosticExecutionCard schema is unsupported.")
    cells = _texts(raw["cells"], "DiagnosticExecutionCard cells")
    seeds = raw["seeds"]
    if not isinstance(seeds, list) or not seeds or any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in seeds):
        raise ArtifactValidationError("DiagnosticExecutionCard seeds are invalid.")
    normalized = {
        "schema_version": DIAGNOSTIC_EXECUTION_CARD_SCHEMA,
        "card_id": _identifier(raw["card_id"], "DiagnosticExecutionCard ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "DiagnosticExecutionCard candidate"),
        "method_sha256": _sha(raw["method_sha256"], "DiagnosticExecutionCard method"),
        "experiment_plan_sha256": _sha(raw["experiment_plan_sha256"], "DiagnosticExecutionCard experiment"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "DiagnosticExecutionCard evidence"),
        "development_split": _development_split(
            raw["development_split"], "DiagnosticExecutionCard split"
        ),
        "cells": cells,
        "observable": _text(raw["observable"], "DiagnosticExecutionCard observable"),
        "decision_rule": _text(raw["decision_rule"], "DiagnosticExecutionCard rule"),
        "seeds": list(seeds),
        "expected_artifacts": _texts(raw["expected_artifacts"], "DiagnosticExecutionCard artifacts"),
    }
    return _content_bound(normalized, id_field="card_id", prefix="diagnostic-card")


def compile_diagnostic_execution_card(
    *,
    candidate_sha256: str,
    method_sha256: str,
    evidence_view_sha256: str,
    experiment_plan: Mapping[str, object],
) -> dict[str, object]:
    plan = validate_minimum_experiment_plan(experiment_plan)
    body = {
        "schema_version": DIAGNOSTIC_EXECUTION_CARD_SCHEMA,
        "candidate_sha256": candidate_sha256,
        "method_sha256": method_sha256,
        "experiment_plan_sha256": hashlib.sha256(canonical_json_bytes(plan)).hexdigest(),
        "evidence_view_sha256": evidence_view_sha256,
        "development_split": plan["development_split"],
        "cells": [*plan["baselines"], *plan["ablations"]],
        "observable": str(plan["dependent_variables"][0]),
        "decision_rule": plan["success_rule"],
        "seeds": plan["seeds"],
        "expected_artifacts": ["metrics.json", "run-manifest.json", "decision.json"],
    }
    return validate_diagnostic_execution_card(
        {"card_id": _derived("diagnostic-card", body), **body}
    )


def validate_complete_execution_card(value: object) -> dict[str, object]:
    fields = {
        "analysis_plan",
        "assets", "candidate_sha256", "card_id", "decision_rules", "development_split",
        "evidence_view_sha256", "expected_artifacts", "experiment_kind",
        "experiment_plan_sha256", "measurements", "method_sha256", "non_goals",
        "procedures", "repetitions", "research_question", "resource_requirements", "schema_version", "seeds",
    }
    optional_fields = set()
    if isinstance(value, Mapping):
        optional_fields |= ({'execution_target'} if 'execution_target' in value else set())
        optional_fields |= ({'subject_api'} if 'subject_api' in value else set())
        scope_fields = {'experiment_scope', 'scope_reason', 'upgrade_conditions',
                        'source_state_ref', 'scope_state_ref_sha256', 'policy_view_sha256'}
        present_scope = scope_fields & set(value)
        if present_scope and present_scope != scope_fields:
            raise ArtifactValidationError('CompleteExecutionCard scope binding is incomplete.')
        optional_fields |= present_scope
    if optional_fields and not (
            optional_fields <= {'execution_target', 'subject_api'}
            or optional_fields >= {'experiment_scope', 'scope_reason', 'upgrade_conditions',
                                   'source_state_ref', 'scope_state_ref_sha256', 'policy_view_sha256'}):
        raise ArtifactValidationError('CompleteExecutionCard execution target fields are incomplete.')
    fields |= optional_fields
    raw = _exact(value, fields, "CompleteExecutionCard")
    from .api_analysis import validate_plan
    analysis_plan = validate_plan(raw['analysis_plan'])
    if raw["schema_version"] != COMPLETE_EXECUTION_CARD_SCHEMA:
        raise ArtifactValidationError("CompleteExecutionCard schema is unsupported.")
    rules = _exact(raw["decision_rules"], {"supports", "fails", "inconclusive", "stop_conditions"}, "Execution card decision rules")
    if raw["experiment_kind"] not in {"exploratory", "validation", "full"}:
        raise ArtifactValidationError("CompleteExecutionCard kind is invalid.")
    if 'execution_target' in raw:
        if raw['execution_target'] not in {'local_code', 'subject_api'}:
            raise ArtifactValidationError('CompleteExecutionCard execution target is invalid.')
        if raw['execution_target'] == 'subject_api':
            from .subject_api import validate_subject_experiment
            subject_api = validate_subject_experiment(raw.get('subject_api'))
            if subject_api['repetitions'] != raw['repetitions']:
                raise ArtifactValidationError('Subject API repetitions differ from the execution card.')
            card_metrics = [
                str(item.get('metric')) for item in raw['measurements']
                if isinstance(item, Mapping)
            ]
            if subject_api['metrics'] != card_metrics:
                raise ArtifactValidationError('Subject API metrics differ from the execution card.')
            if subject_api['stop_conditions'] != raw['decision_rules']['stop_conditions']:
                raise ArtifactValidationError('Subject API stop conditions differ from the execution card.')
        elif raw.get('subject_api') is not None:
            raise ArtifactValidationError('Local code execution cannot carry a subject API section.')
    scope_binding = None
    if 'experiment_scope' in raw:
        scope_binding = {
            'experiment_scope': raw['experiment_scope'],
            'scope_reason': _text(raw['scope_reason'], 'Execution card scope reason', limit=4096),
            'upgrade_conditions': _texts(raw['upgrade_conditions'], 'Execution card upgrade conditions',
                                          allow_empty=raw['experiment_scope'] == 'complete'),
            'source_state_ref': _state_ref(raw['source_state_ref'], 'Execution card source StateRef'),
            'scope_state_ref_sha256': _sha(raw['scope_state_ref_sha256'], 'Execution card scope StateRef'),
            'policy_view_sha256': _sha(raw['policy_view_sha256'], 'Execution card Policy view'),
        }
        if scope_binding['experiment_scope'] not in {'exploratory', 'complete'}:
            raise ArtifactValidationError('Execution card experiment scope is invalid.')
    assets = [_complete_asset(item) for item in raw["assets"]] if isinstance(raw["assets"], list) else []
    procedures = [_complete_procedure(item) for item in raw["procedures"]] if isinstance(raw["procedures"], list) else []
    measurements = [_complete_measurement(item) for item in raw["measurements"]] if isinstance(raw["measurements"], list) else []
    requirements = [_resource_requirement(item) for item in raw["resource_requirements"]] if isinstance(raw["resource_requirements"], list) else []
    if not assets or not procedures or not measurements or not requirements:
        raise ArtifactValidationError("CompleteExecutionCard handoff sections are incomplete.")
    if len({item["asset_id"] for item in assets}) != len(assets):
        raise ArtifactValidationError("CompleteExecutionCard repeats an asset.")
    if len({item["metric"] for item in measurements}) != len(measurements):
        raise ArtifactValidationError("CompleteExecutionCard repeats a measurement.")
    if len({item["resource_type"] for item in requirements}) != len(requirements):
        raise ArtifactValidationError("CompleteExecutionCard repeats a resource requirement.")
    step_ids: set[str] = set()
    for item in procedures:
        if item["step_id"] in step_ids or not set(item["depends_on"]) <= step_ids:
            raise ArtifactValidationError("Execution card procedures must depend only on earlier unique steps.")
        step_ids.add(str(item["step_id"]))
    if not isinstance(raw["expected_artifacts"], list) or not raw["expected_artifacts"]:
        raise ArtifactValidationError("CompleteExecutionCard expected artifacts are invalid.")
    artifacts = []
    for item in raw["expected_artifacts"]:
        row = _exact(item, {"artifact_id", "produced_by", "contents"}, "Expected execution artifact")
        produced_by = _identifier(row["produced_by"], "Expected execution artifact producer")
        if produced_by not in step_ids:
            raise ArtifactValidationError("Expected execution artifact references an unknown procedure.")
        artifacts.append({"artifact_id": _identifier(row["artifact_id"], "Expected execution artifact ID"),
            "produced_by": produced_by, "contents": _text(row["contents"], "Expected execution artifact contents")})
    if len({item["artifact_id"] for item in artifacts}) != len(artifacts):
        raise ArtifactValidationError("CompleteExecutionCard repeats an expected artifact.")
    repetitions = raw["repetitions"]
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or not 1 <= repetitions <= 64:
        raise ArtifactValidationError("CompleteExecutionCard repetitions are invalid.")
    normalized = {
        "schema_version": COMPLETE_EXECUTION_CARD_SCHEMA,
        "analysis_plan": analysis_plan,
        "card_id": _identifier(raw["card_id"], "CompleteExecutionCard ID"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "CompleteExecutionCard candidate"),
        "method_sha256": _sha(raw["method_sha256"], "CompleteExecutionCard method"),
        "experiment_plan_sha256": _sha(raw["experiment_plan_sha256"], "CompleteExecutionCard experiment"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "CompleteExecutionCard evidence"),
        "experiment_kind": raw["experiment_kind"],
        "research_question": _text(raw["research_question"], "CompleteExecutionCard question"),
        "non_goals": _texts(raw["non_goals"], "CompleteExecutionCard non-goals", allow_empty=True),
        "development_split": _development_split(raw["development_split"], "CompleteExecutionCard split"),
        "assets": assets, "procedures": procedures, "measurements": measurements,
        "seeds": list(raw["seeds"]), "repetitions": repetitions,
        "resource_requirements": requirements,
        "decision_rules": {
            "supports": _text(rules["supports"], "Execution card support rule"),
            "fails": _text(rules["fails"], "Execution card failure rule"),
            "inconclusive": _text(rules["inconclusive"], "Execution card inconclusive rule"),
            "stop_conditions": _texts(rules["stop_conditions"], "Execution card stop conditions"),
        },
        "expected_artifacts": artifacts,
    }
    if 'execution_target' in optional_fields:
        normalized['execution_target'] = raw['execution_target']
        if raw['execution_target'] == 'subject_api':
            normalized['subject_api'] = subject_api
            normalized['analysis_plan'] = analysis_plan
    if scope_binding:
        normalized.update(scope_binding)
    if (not normalized["seeds"]
            or any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in normalized["seeds"])
            or len(normalized["seeds"]) != len(set(normalized["seeds"]))):
        raise ArtifactValidationError("CompleteExecutionCard seeds are invalid.")
    return _content_bound(normalized, id_field="card_id", prefix="complete-execution-card")


def compile_complete_execution_card(
    *, candidate_sha256: str, method_sha256: str, evidence_view_sha256: str,
    experiment_plan: Mapping[str, object],
) -> dict[str, object]:
    plan = validate_experiment_plan(experiment_plan)
    if candidate_sha256 != plan["candidate_sha256"] or method_sha256 != plan["method_sha256"]:
        raise ArtifactValidationError("CompleteExecutionCard inputs differ from the experiment plan.")
    body = {
        "schema_version": COMPLETE_EXECUTION_CARD_SCHEMA,
        "candidate_sha256": candidate_sha256,
        "method_sha256": method_sha256,
        "experiment_plan_sha256": _digest(plan),
        "analysis_plan": plan['analysis_plan'],
        "evidence_view_sha256": evidence_view_sha256,
        "experiment_kind": plan["experiment_kind"],
        "research_question": plan["research_question"],
        "non_goals": plan["non_goals"],
        "development_split": plan["development_split"],
        "assets": plan["assets"],
        "procedures": plan["procedures"],
        "measurements": plan["measurements"],
        "seeds": plan["seeds"],
        "repetitions": plan["repetitions"],
        "resource_requirements": plan["resource_requirements"],
        "decision_rules": {
            "supports": plan["success_rule"],
            "fails": plan["failure_interpretation"],
            "inconclusive": plan["inconclusive_interpretation"],
            "stop_conditions": plan["stop_conditions"],
        },
        "expected_artifacts": plan["expected_artifacts"],
    }
    if 'execution_target' in plan:
        body['execution_target'] = plan['execution_target']
        if plan['execution_target'] == 'subject_api':
            body['subject_api'] = plan['subject_api']
            body['analysis_plan'] = plan['analysis_plan']
    for key in ('experiment_scope', 'scope_reason', 'upgrade_conditions',
                'source_state_ref', 'scope_state_ref_sha256', 'policy_view_sha256'):
        if key in plan:
            body[key] = plan[key]
    return validate_complete_execution_card({"card_id": _derived("complete-execution-card", body), **body})


def validate_execution_card(value: object) -> dict[str, object]:
    if isinstance(value, Mapping) and value.get("schema_version") == COMPLETE_EXECUTION_CARD_SCHEMA:
        return validate_complete_execution_card(value)
    return validate_diagnostic_execution_card(value)


def validate_agent_proposal_package(value: object) -> dict[str, object]:
    from .exploration_design import PACKAGE_SCHEMA, validate_joint_package
    if isinstance(value, Mapping) and value.get('schema_version') == PACKAGE_SCHEMA:
        return validate_joint_package(value)
    raw = _exact(
        value,
        {
            "anchor_sha256",
            "candidate_sha256",
            "design_ledger_sha256",
            "diagnostic_card_sha256",
            "evidence_view_sha256",
            "experiment_plan_sha256",
            "hypothesis_review_sha256",
            "method_sha256",
            "package_id",
            "projection",
            "schema_version",
        },
        "AgentProposalPackage",
    )
    if raw["schema_version"] != AGENT_PROPOSAL_PACKAGE_SCHEMA:
        raise ArtifactValidationError("AgentProposalPackage schema is unsupported.")
    normalized = {
        "schema_version": AGENT_PROPOSAL_PACKAGE_SCHEMA,
        "package_id": _identifier(raw["package_id"], "AgentProposalPackage ID"),
        "anchor_sha256": _sha(raw["anchor_sha256"], "AgentProposalPackage anchor"),
        "evidence_view_sha256": _sha(raw["evidence_view_sha256"], "AgentProposalPackage evidence"),
        "candidate_sha256": _sha(raw["candidate_sha256"], "AgentProposalPackage candidate"),
        "hypothesis_review_sha256": _sha(
            raw["hypothesis_review_sha256"],
            "AgentProposalPackage hypothesis review",
        ),
        "method_sha256": _sha(raw["method_sha256"], "AgentProposalPackage method"),
        "experiment_plan_sha256": _sha(raw["experiment_plan_sha256"], "AgentProposalPackage experiment"),
        "diagnostic_card_sha256": _sha(raw["diagnostic_card_sha256"], "AgentProposalPackage card"),
        "design_ledger_sha256": _sha(
            raw["design_ledger_sha256"], "AgentProposalPackage design ledger"
        ),
        "projection": _text(raw["projection"], "AgentProposalPackage projection", limit=16384),
    }
    return _content_bound(normalized, id_field="package_id", prefix="agent-proposal")


def build_agent_proposal_package(**fields: object) -> dict[str, object]:
    body = {"schema_version": AGENT_PROPOSAL_PACKAGE_SCHEMA, **fields}
    return validate_agent_proposal_package(
        {"package_id": _derived("agent-proposal", body), **body}
    )

from typing import Mapping, Sequence

from edara.errors import ArtifactValidationError
from .kernel_contracts import _model_name

PROPOSAL_OBLIGATION_STATE_SCHEMA = "edara.proposal-obligation-state/v1"

PROPOSAL_PREFIX_VERDICT_SCHEMA = "edara.proposal-prefix-verdict/v1"

_OBLIGATION_KINDS = {
    "problem_anchor_bound",
    "hypothesis_available",
    "hypothesis_reviewed",
    "hypothesis_selected",
    "method_evidence_bound",
    "minimum_experiment_falsifiable",
    "proposal_review_complete",
    "blocking_issues_resolved",
    "diagnostic_handoff_verified",
}

def validate_proposal_evidence_source_bindings(
    evidence_view: object,
    *,
    evidence_prefix_verdict: object,
    evidence_sources: object,
    read_source=None,
) -> dict[str, object]:
    """Rebuild and compare the W12 view against its accepted W11 source artifacts."""

    view = validate_proposal_evidence_view(evidence_view)
    if view['schema_version'] == 'edara.proposal-evidence-view/v5':
        from .proposal_evidence_v5 import _legacy, verify_sources
        if read_source is None:
            raise ArtifactValidationError('Conditional Evidence requires its canonical source reader.')
        validate_proposal_evidence_source_bindings(_legacy(view),
            evidence_prefix_verdict=evidence_prefix_verdict, evidence_sources=evidence_sources)
        return verify_sources(view, read_source)
    sources = dict(evidence_prefix_verdict=evidence_prefix_verdict, evidence_sources=evidence_sources)
    if view['schema_version'] in {
        PROPOSAL_EVIDENCE_VIEW_V2_SCHEMA,
        PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA,
    }:
        expected = build_native_proposal_evidence_view(source_state_ref=view['source_state_ref'],
            completion_ref=view['completion_ref'],
            open_questions=view.get('open_questions', ()),
            limitations=view.get('limitations', ()),
            **sources)
    else:
        expected = build_proposal_evidence_view(source_snapshot_sha256=str(view['source_snapshot_sha256']), **sources)
    if view != expected:
        raise ArtifactValidationError(
            "ProposalEvidenceView differs from its W11 source artifacts."
        )
    return view

def validate_proposal_obligation_state(value: object) -> dict[str, object]:
    raw = _exact(value, {"obligations", "schema_version", "state_id"}, "ProposalObligationState")
    if raw["schema_version"] != PROPOSAL_OBLIGATION_STATE_SCHEMA or not isinstance(raw["obligations"], list):
        raise ArtifactValidationError("ProposalObligationState is invalid.")
    obligations = []
    for item in raw["obligations"]:
        row = _exact(item, {"kind", "status", "verification_sha256"}, "Proposal obligation")
        kind = _identifier(row["kind"], "Proposal obligation kind")
        if kind not in _OBLIGATION_KINDS or row["status"] not in {"blocked", "satisfied", "unsatisfied"}:
            raise ArtifactValidationError("Proposal obligation value is invalid.")
        obligations.append({"kind": kind, "status": row["status"], "verification_sha256": _optional_sha(row["verification_sha256"], "Proposal obligation verification")})
    obligations.sort(key=lambda item: str(item["kind"]))
    kinds = [str(item["kind"]) for item in obligations]
    if set(kinds) != _OBLIGATION_KINDS or len(kinds) != len(set(kinds)):
        raise ArtifactValidationError("Proposal obligations are incomplete or duplicated.")
    normalized = {"schema_version": PROPOSAL_OBLIGATION_STATE_SCHEMA, "state_id": _identifier(raw["state_id"], "ProposalObligationState ID"), "obligations": obligations}
    return _content_bound(normalized, id_field="state_id", prefix="proposal-obligations")

def build_proposal_obligation_state(*, satisfied: Mapping[str, str | None], blocked: Sequence[str] = ()) -> dict[str, object]:
    blocked_set = set(blocked)
    if not blocked_set <= _OBLIGATION_KINDS:
        raise ArtifactValidationError("Unknown Proposal obligation blocker.")
    obligations = [
        {
            "kind": kind,
            "status": "blocked" if kind in blocked_set else ("satisfied" if kind in satisfied else "unsatisfied"),
            "verification_sha256": satisfied.get(kind),
        }
        for kind in sorted(_OBLIGATION_KINDS)
    ]
    body = {"schema_version": PROPOSAL_OBLIGATION_STATE_SCHEMA, "obligations": obligations}
    return validate_proposal_obligation_state(
        {"state_id": _derived("proposal-obligations", body), **body}
    )

def validate_proposal_prefix_verdict(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"checks", "evaluator_identity", "package_sha256", "reason_code", "schema_version", "status", "verdict_id"},
        "ProposalPrefixVerdict",
    )
    if raw["schema_version"] != PROPOSAL_PREFIX_VERDICT_SCHEMA or raw["status"] not in {"ready_for_diagnostic", "rejected"}:
        raise ArtifactValidationError("ProposalPrefixVerdict schema or status is invalid.")
    checks_raw = _exact(
        raw["checks"],
        {"active_evidence_bound", "diagnostic_card_valid", "experiment_falsifiable", "hard_blockers", "review_independent", "selected_hypothesis_reviewed"},
        "ProposalPrefixVerdict checks",
    )
    boolean_fields = (
        "active_evidence_bound",
        "diagnostic_card_valid",
        "experiment_falsifiable",
        "review_independent",
        "selected_hypothesis_reviewed",
    )
    if any(not isinstance(checks_raw[name], bool) for name in boolean_fields):
        raise ArtifactValidationError(
            "ProposalPrefixVerdict boolean checks are invalid."
        )
    checks = {
        "active_evidence_bound": checks_raw["active_evidence_bound"],
        "diagnostic_card_valid": checks_raw["diagnostic_card_valid"],
        "experiment_falsifiable": checks_raw["experiment_falsifiable"],
        "hard_blockers": checks_raw["hard_blockers"],
        "review_independent": checks_raw["review_independent"],
        "selected_hypothesis_reviewed": checks_raw["selected_hypothesis_reviewed"],
    }
    if isinstance(checks["hard_blockers"], bool) or not isinstance(checks["hard_blockers"], int) or checks["hard_blockers"] < 0:
        raise ArtifactValidationError("ProposalPrefixVerdict blocker count is invalid.")
    ready = all(checks[name] is True for name in ("active_evidence_bound", "diagnostic_card_valid", "experiment_falsifiable", "review_independent", "selected_hypothesis_reviewed")) and checks["hard_blockers"] == 0
    if (raw["status"] == "ready_for_diagnostic") != ready:
        raise ArtifactValidationError("ProposalPrefixVerdict cannot override deterministic checks.")
    reason = raw["reason_code"]
    if reason is not None:
        reason = _identifier(reason, "ProposalPrefixVerdict reason")
    if ready and reason is not None:
        raise ArtifactValidationError("Ready ProposalPrefixVerdict cannot have a failure reason.")
    if not ready and reason is None:
        raise ArtifactValidationError("Rejected ProposalPrefixVerdict requires a reason.")
    normalized = {
        "schema_version": PROPOSAL_PREFIX_VERDICT_SCHEMA,
        "verdict_id": _identifier(raw["verdict_id"], "ProposalPrefixVerdict ID"),
        "package_sha256": _sha(raw["package_sha256"], "ProposalPrefixVerdict package"),
        "evaluator_identity": _identity(raw["evaluator_identity"], "Proposal evaluator identity"),
        "status": raw["status"],
        "reason_code": reason,
        "checks": checks,
    }
    return _content_bound(normalized, id_field="verdict_id", prefix="proposal-verdict")

def build_proposal_prefix_verdict(**fields: object) -> dict[str, object]:
    body = {"schema_version": PROPOSAL_PREFIX_VERDICT_SCHEMA, **fields}
    return validate_proposal_prefix_verdict(
        {"verdict_id": _derived("proposal-verdict", body), **body}
    )

def evaluate_proposal_prefix(
    *,
    package: object,
    problem_anchor: object,
    evidence_view: object,
    evidence_prefix_verdict: object,
    evidence_sources: object,
    hypothesis_set: object,
    hypothesis_review: object,
    method: object,
    experiment_plan: object,
    diagnostic_card: object,
    issue_ledger: object,
    obligation_state: object,
    evaluator_identity: Mapping[str, object],
    read_source=None,
) -> dict[str, object]:
    """Derive the proposal-prefix verdict from validated, cross-bound artifacts."""

    normalized_package = validate_agent_proposal_package(package)
    anchor = validate_problem_anchor(problem_anchor)
    view = validate_proposal_evidence_source_bindings(
        evidence_view,
        evidence_prefix_verdict=evidence_prefix_verdict,
        evidence_sources=evidence_sources,
        read_source=read_source,
    )
    candidates = validate_hypothesis_set(hypothesis_set)
    review = validate_hypothesis_review(hypothesis_review)
    normalized_method = validate_method_design(method)
    plan = validate_experiment_plan(experiment_plan)
    card = validate_execution_card(diagnostic_card)
    ledger = validate_proposal_issue_ledger(issue_ledger)
    obligations = validate_proposal_obligation_state(obligation_state)
    role_identities = validate_proposal_role_identities(
        proposer_identity=review["proposer_identity"],
        reviewer_identity=review["reviewer_identity"],
        evaluator_identity=evaluator_identity,
    )
    evaluator = role_identities["evaluator"]

    selected_id = candidates["selected_candidate_id"]
    if selected_id is None:
        raise ArtifactValidationError(
            "Proposal prefix requires a selected HypothesisCandidate."
        )
    selected = next(
        item for item in candidates["candidates"] if item["candidate_id"] == selected_id
    )
    bindings = {
        "anchor_sha256": _digest(anchor),
        "evidence_view_sha256": _digest(view),
        "candidate_sha256": _digest(selected),
        "hypothesis_review_sha256": _digest(review),
        "method_sha256": _digest(normalized_method),
        "experiment_plan_sha256": _digest(plan),
        "diagnostic_card_sha256": _digest(card),
        "design_ledger_sha256": _digest(ledger),
    }
    for field, expected in bindings.items():
        if normalized_package[field] != expected:
            raise ArtifactValidationError(
                f"AgentProposalPackage {field} is cross-bound."
            )

    evidence_sha256 = bindings["evidence_view_sha256"]
    validate_proposal_evidence_binding(
        anchor,
        view,
        context="ProblemAnchor",
        evidence_ids_field=None,
    )
    if candidates["evidence_view_sha256"] != evidence_sha256:
        raise ArtifactValidationError("HypothesisSet Evidence view is cross-bound.")
    exploratory = (
        view["schema_version"] == PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA
        or (
            view["schema_version"] in {PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA, "edara.proposal-evidence-view/v5"}
            and view.get("evidence_status") == "inconclusive"
        )
    )
    validate_proposal_evidence_binding(selected, view, context="Selected hypothesis", allow_empty=exploratory)
    validate_proposal_evidence_binding(
        normalized_method, view, context="MethodDesign", allow_empty=exploratory
    )
    validate_proposal_evidence_binding(
        review,
        view,
        context="HypothesisReview",
        evidence_ids_field=None,
    )
    validate_proposal_evidence_binding(
        card,
        view,
        context="DiagnosticExecutionCard",
        evidence_ids_field=None,
    )
    for issue in [*review["issues"], *ledger["issues"]]:
        validate_proposal_evidence_membership(
            issue["evidence_ids"],
            view,
            context="Proposal issue Evidence",
            allow_empty=True,
        )

    candidate_sha256 = bindings["candidate_sha256"]
    method_sha256 = bindings["method_sha256"]
    experiment_sha256 = bindings["experiment_plan_sha256"]
    if review["candidate_sha256"] != candidate_sha256:
        raise ArtifactValidationError("HypothesisReview candidate is cross-bound.")
    if normalized_method["candidate_sha256"] != candidate_sha256:
        raise ArtifactValidationError("MethodDesign candidate is cross-bound.")
    if (
        plan["candidate_sha256"] != candidate_sha256
        or plan["method_sha256"] != method_sha256
    ):
        raise ArtifactValidationError("MinimumExperimentPlan is cross-bound.")
    if (
        card["candidate_sha256"] != candidate_sha256
        or card["method_sha256"] != method_sha256
        or card["experiment_plan_sha256"] != experiment_sha256
    ):
        raise ArtifactValidationError("DiagnosticExecutionCard is cross-bound.")
    if ledger["candidate_sha256"] != candidate_sha256:
        raise ArtifactValidationError("ProposalIssueLedger candidate is cross-bound.")
    if ledger["proposer_identity"] != review["proposer_identity"]:
        raise ArtifactValidationError("Proposal review proposer identities differ.")
    if ledger["reviewer_identity"] != review["reviewer_identity"]:
        raise ArtifactValidationError("Proposal review reviewer identities differ.")
    _require_independent_identity(
        evaluator, ledger["reviewer_identity"], "Proposal evaluator identity"
    )
    expected_review_sha256 = build_proposal_design_review_binding(
        proposer_identity=ledger["proposer_identity"],
        reviewer_identity=ledger["reviewer_identity"],
        reviewer_receipt_sha256=ledger["reviewer_receipt_sha256"],
        issues=ledger["issues"],
        candidate=selected,
        method=normalized_method,
        experiment_plan=plan,
        evidence_view=view,
    )
    if ledger["review_sha256"] != expected_review_sha256:
        raise ArtifactValidationError(
            "ProposalIssueLedger review binding is invalid."
        )

    obligation_by_kind = {
        str(item["kind"]): item
        for item in obligations["obligations"]
    }
    obligation_bindings = {
        "blocking_issues_resolved": _digest(ledger),
        "diagnostic_handoff_verified": _digest(card),
        "hypothesis_available": _digest(candidates),
        "hypothesis_reviewed": _digest(review),
        "hypothesis_selected": _digest(candidates),
        "method_evidence_bound": _digest(normalized_method),
        "minimum_experiment_falsifiable": _digest(plan),
        "problem_anchor_bound": _digest(anchor),
        "proposal_review_complete": _digest(ledger),
    }

    def satisfied(*names: str) -> bool:
        return all(
            obligation_by_kind[name]["status"] == "satisfied"
            and obligation_by_kind[name]["verification_sha256"]
            == obligation_bindings[name]
            for name in names
        )
    open_issues = [item for item in ledger["issues"] if item["status"] == "open"]
    hard_blockers = sum(
        item["failure_class"] == "hard_blocker" for item in open_issues
    )
    checks = {
        "active_evidence_bound": satisfied(
            "problem_anchor_bound", "hypothesis_available", "method_evidence_bound"
        ),
        "diagnostic_card_valid": satisfied(
            "blocking_issues_resolved", "diagnostic_handoff_verified"
        )
        and not ledger["issues"],
        "experiment_falsifiable": satisfied("minimum_experiment_falsifiable"),
        "hard_blockers": hard_blockers,
        "review_independent": satisfied("proposal_review_complete"),
        "selected_hypothesis_reviewed": review["verdict"] == "accepted"
        and satisfied("hypothesis_reviewed", "hypothesis_selected"),
    }
    ready = all(
        checks[name] is True
        for name in (
            "active_evidence_bound",
            "diagnostic_card_valid",
            "experiment_falsifiable",
            "review_independent",
            "selected_hypothesis_reviewed",
        )
    ) and hard_blockers == 0
    return build_proposal_prefix_verdict(
        package_sha256=_digest(normalized_package),
        evaluator_identity=evaluator,
        status="ready_for_diagnostic" if ready else "rejected",
        reason_code=None if ready else "proposal_prefix_requirements_failed",
        checks=checks,
    )

from typing import Mapping

from edara.errors import ArtifactValidationError
from .kernel_contracts import _model_name

PROPOSAL_MODEL_ROLE_BINDING_SCHEMA = "edara.proposal-model-role-binding/v1"

def validate_proposal_model_role_binding(value: object) -> dict[str, object]:
    """Validate the immutable proposer/reviewer identities for one Proposal run."""

    raw = _exact(
        value,
        {
            "base_config_sha256",
            "proposer_identity",
            "reviewer_identity",
            "schema_version",
        },
        "ProposalModelRoleBinding",
    )
    if raw["schema_version"] != PROPOSAL_MODEL_ROLE_BINDING_SCHEMA:
        raise ArtifactValidationError(
            "ProposalModelRoleBinding schema is unsupported."
        )
    identities = validate_proposal_role_identities(
        proposer_identity=raw["proposer_identity"],
        reviewer_identity=raw["reviewer_identity"],
    )
    return {
        "schema_version": PROPOSAL_MODEL_ROLE_BINDING_SCHEMA,
        "base_config_sha256": _sha(
            raw["base_config_sha256"], "Proposal base config SHA-256"
        ),
        "proposer_identity": identities["proposer"],
        "reviewer_identity": identities["reviewer"],
    }

def build_proposal_model_role_binding(
    *,
    base_config_sha256: str,
    proposer_identity: Mapping[str, object],
    reviewer_identity: Mapping[str, object],
) -> dict[str, object]:
    return validate_proposal_model_role_binding(
        {
            "schema_version": PROPOSAL_MODEL_ROLE_BINDING_SCHEMA,
            "base_config_sha256": base_config_sha256,
            "proposer_identity": dict(proposer_identity),
            "reviewer_identity": dict(reviewer_identity),
        }
    )
