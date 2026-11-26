"""Exact-version Plan edits; no inferred science or historical payload migration."""
from __future__ import annotations

from copy import deepcopy
from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.output_contract import strict_equal
from ..experiments.catalog import ResourceNeed

PLAN_REVISION_CONTRACT = "experiment-plan-design/v3"
PLAN_SOURCE_CONTRACT = "experiment-plan-design/v4"
RESOURCE_REFERENCE_CONTRACT = "plan-resource-references/v1"
REQUIREMENT_CLASSIFICATION_CONTRACT = "plan-source-classifications/v1"
PLAN_EDIT_CONTRACTS = {PLAN_REVISION_CONTRACT, PLAN_SOURCE_CONTRACT}
POLICY_REASONS = ('scope_change', 'evidence_needed', 'scientific_choice', 'declined')
LOCKED_FIELDS = frozenset({"proposal_version_id", "mandate_version", "rq_ids",
                           "exposed_result_ids", "result_informed", "design_contract"})
FIELD_OWNERSHIP = {
    "analysis": "Truth targets, scoring formulae, estimands, aggregation, multiplicity and statistical inference.",
    "protocol": "Condition operations, model roles, prompts and computational-budget allocation.",
    "sampling_plan": "Scenario generation, sample counts and reuse across conditions.",
    "units": "Identifiers of execution/record units, not metric names. For batches, define their mapping to sampled observations in sampling_plan.",
    "conditions": "The actual experimental comparison conditions; applicability assumptions belong in protocol or limitations.",
    "independent_unit": "The unit treated as independent in inference; keep this definition identical to analysis.independent_unit.",
    "hypothesis": "A self-contained mechanism and its main falsifiable prediction, faithful to the bound Proposal; statistical and operating details belong in their fields.",
    "seeds": "Random seeds; preserve values already fixed upstream here and refer to this field elsewhere. Disclose choices still pending; do not claim randomization was executed.",
    "stop_conditions": "Prospective stopping conditions.",
    "resource_requirements": "Only external model API, compute and access capabilities; never science or completed checks.",
}


class PlanModelNeed(ResourceNeed):
    kind: Literal["model"] = "model"


class PlanComputeNeed(ResourceNeed):
    kind: Literal["compute"] = "compute"


class PlanAccessNeed(Contract):
    resource_id: str = Field(min_length=1)
    purpose: str = Field(min_length=3)


class PlanResourceRequirements(Contract):
    model_api: tuple[PlanModelNeed, ...] = ()
    compute: tuple[PlanComputeNeed, ...] = ()
    access: tuple[PlanAccessNeed, ...] = ()


def resource_schema(packet=None):
    schema = PlanResourceRequirements.model_json_schema()
    if packet is None or packet.get('resource_reference_contract') is None:
        return schema
    if packet['resource_reference_contract'] != RESOURCE_REFERENCE_CONTRACT:
        raise FrameworkError('author_contract_invalid', 'Unknown Plan resource reference contract')
    entries = packet.get('experimental_materials', {}).get('resource_inventory', {}).get('entries', [])
    def references(kind=None):
        ids = sorted({entry['id'] for entry in entries if kind is None or entry.get('kind') == kind})
        return {'type': 'string', 'enum': ids} if ids else False
    for name, kind in (('PlanModelNeed', 'model'), ('PlanComputeNeed', 'compute')):
        schema['$defs'][name]['properties']['candidate_ids']['items'] = references(kind)
    schema['$defs']['PlanAccessNeed']['properties']['resource_id'] = references()
    return schema


def classification_requirement_ids(packet):
    marker = packet.get('requirement_classification_contract')
    if marker not in {None, REQUIREMENT_CLASSIFICATION_CONTRACT}:
        raise FrameworkError('author_contract_invalid', 'Unknown Plan requirement classification contract')
    return sorted({item['requirement_id'] for item in packet.get('plan_requirements', [])
                   if isinstance(item, dict) and item.get('requirement_id')
                   and (marker is None or item.get('verification_stage') is None)})


def configure_plan_packet(packet, *, base_version_id=None, retain_plan_eligible=False, version=PLAN_SOURCE_CONTRACT):
    """Called only while constructing a new, unsent author packet."""
    from .author_contract import plan_output_schema

    if version not in PLAN_EDIT_CONTRACTS:raise FrameworkError('author_contract_invalid','Unsupported Plan editing contract')
    packet["author_contract_version"] = version
    if base_version_id:
        if not isinstance(packet.get("target"), dict):
            raise FrameworkError("author_contract_invalid", "Revision requires the exact target payload")
        packet["base_version_id"] = base_version_id
    elif packet.get("target") is not None:
        raise FrameworkError("author_contract_invalid", "A target payload requires its exact version identity")
    if packet.get("retain_plan_version"):
        if packet["retain_plan_version"] != base_version_id or not retain_plan_eligible:
            packet.pop("retain_plan_version")
        else:
            packet["retain_plan_eligible"] = True
    packet["plan_field_guidance_version"] = "plan-field-meaning/v1"
    packet["field_ownership"] = dict(FIELD_OWNERSHIP)
    guidance = (
        " Each scientific rule has the authoritative location in field_ownership. Other descriptions refer to it; "
        "do not repeat independently editable parameters. resource_requirements accepts only model_api, compute and "
        "access capabilities. Explicitly relocate old scientific entries through replacements; never silently discard "
        "them. A revision returns base_version_id, replacements and reason. Replace complete top-level field values, "
        "including whole arrays or objects; omitted fields remain unchanged. Do not return the full Plan for a revision. "
        "The supplied Review references are bound by the original packet and routing receipt. Describe the changes "
        "in reason; an author's explanation does not establish that Review findings are resolved. "
        "For original mixed or unclassified obligations listed in plan_requirements, explicitly supply "
        "requirement_interpretations with the original requirement_id, reason and nonempty parts classified as "
        "design, preparation or execution. Preserve the complete original obligation; interpretation is not "
        "fulfillment and never changes the original requirement record. When revision needs a scope change, "
        "new evidence or a scientific choice, or you decline to revise, return base_version_id, needs_policy "
        "(scope_change, evidence_needed, scientific_choice or declined), and reason instead of an artifact.")
    if version == PLAN_SOURCE_CONTRACT:
        packet['resource_reference_contract'] = RESOURCE_REFERENCE_CONTRACT
        packet['requirement_classification_contract'] = REQUIREMENT_CLASSIFICATION_CONTRACT
        guidance = (
            " Revise only the delegated scientific defect. Do not normalize an accepted legacy Plan merely because "
            "its fields differ from current conventions. Omitted fields retain their exact values. Return "
            "base_version_id, replacements and reason; definition_moves is optional. A move names an existing source, "
            "a vacant target and exact-equal existing uses as local JSON pointers. The program moves the literal and "
            "inserts references; do not emit or change $plan_ref yourself. A move cannot change its original value. "
            "Replace complete top-level values, including whole arrays or objects. Use field_ownership for new "
            "definitions; do not copy scientific parameters into decision_rules as a substitute for references. "
            "Only new or explicitly replaced resource_requirements must contain model_api/compute/access; untouched "
            "legacy content stays in place. Only original obligations without verification_stage may be classified; "
            "already classified obligations retain their existing stage and must not be echoed or reclassified. "
            "Use requirement_classifications for unclassified originals only: exact "
            "requirement_id, reason, and either verification_stage for the whole original text or parts of exact "
            "source quotes with stages. Parts must cover all non-whitespace source wording without overlap. Do not "
            "add words. Historical requirement_interpretations cannot strengthen source authority. Propose a new "
            "scientific obligation through needs_policy/scientific_choice, not under an inherited requirement ID. "
            "Review references remain frozen; your reason is not proof of resolution. Return needs_policy for scope "
            "change, new evidence, scientific choice or refusal; retaining an ineligible Plan cannot qualify it. "
            "Resource candidate_ids and access.resource_id name only supplied resource_inventory entries, not "
            "placeholders. With no matching entries, model_api/compute may still state prospective capabilities "
            "with empty candidate_ids; access must be empty. Preserve unregistered future resource and access "
            "dependencies explicitly in the prospective protocol and limitations instead of inventing IDs or "
            "discarding those obligations. Empty references do not prove availability or authorize execution.")
    packet["authoring_guidance"] = packet.get("authoring_guidance", "") + guidance
    packet["output_schema"] = plan_output_schema(packet)
    return packet


def assemble_plan(value, packet):
    """Apply only declared replacements, retaining every other base value exactly."""
    from ..experiments.models import ExperimentPlan

    contract = packet.get("author_contract_version")
    if contract not in PLAN_EDIT_CONTRACTS:
        return value
    target = packet.get("target")
    has_revision = "replacements" in value or "definition_moves" in value
    has_policy = "needs_policy" in value
    has_keep = "keep_plan" in value or "plan_version_id" in value
    active_modes = sum((has_revision, has_policy, has_keep))
    if active_modes > 1:
        raise FrameworkError(
            "plan_revision_invalid",
            "Plan response cannot combine replacements, needs_policy, and keep_plan",
        )
    if target is not None and active_modes == 0:
        raise FrameworkError(
            "plan_revision_invalid",
            "Use the exact base version, explicit replacements, needs_policy, or keep_plan",
        )
    if value.get("keep_plan") is True:
        from .author_contract import keep_plan_payload
        return keep_plan_payload(value, packet)
    if "keep_plan" in value or "plan_version_id" in value:
        raise FrameworkError("plan_revision_invalid", "Retaining a Plan requires keep_plan=True and exact plan_version_id")
    if 'needs_policy' in value:
        if (target is None or set(value) != {'base_version_id','needs_policy','reason'}
                or value['base_version_id'] != packet.get('base_version_id')
                or value['needs_policy'] not in POLICY_REASONS
                or not isinstance(value['reason'], str) or len(value['reason'].strip()) < 3):
            raise FrameworkError('plan_revision_invalid','A Policy handoff requires the exact delegated base and explicit reason')
        return deepcopy(value)
    if target is not None:
        allowed_keys = {'base_version_id','replacements','reason'} | ({'definition_moves'} if contract == PLAN_SOURCE_CONTRACT else set())
        moves = value.get('definition_moves', [])
        if (not {'base_version_id','replacements','reason'} <= set(value) or not set(value) <= allowed_keys
                or value.get("base_version_id") != packet.get("base_version_id")
                or not isinstance(packet.get("base_version_id"), str)
                or not isinstance(value.get("replacements"), dict) or not (value["replacements"] or moves)
                or not isinstance(moves,list)
                or not isinstance(value.get("reason"), str) or len(value["reason"].strip()) < 3):
            raise FrameworkError("plan_revision_invalid", "Use the exact base version, explicit replacements and reason")
        allowed = set(ExperimentPlan.model_fields) - LOCKED_FIELDS
        if contract == PLAN_SOURCE_CONTRACT:allowed.discard('requirement_interpretations')
        else:allowed.discard('requirement_classifications')
        if not set(value["replacements"]) <= allowed:
            raise FrameworkError("plan_revision_field_forbidden", "Revision names an unknown or locked field")
        result = deepcopy(target)
        result.update(deepcopy(value["replacements"]))
        if contract == PLAN_SOURCE_CONTRACT:
            from ..experiments.definition_refs import _references, _read, _tokens, REF, apply_definition_moves
            for path,destination in _references(result):
                if not strict_equal(_read(target,list(path)),{REF:destination}):
                    raise FrameworkError('plan_definition_reference_invalid','Only the program may create or change a definition reference')
            for move in moves:
                if not isinstance(move,dict) or not isinstance(move.get('uses'),list):
                    raise FrameworkError('plan_definition_reference_invalid','Definition moves need explicit source, target and uses')
                for pointer in [move.get('source'), *move['uses']]:
                    path=_tokens(pointer)
                    if not strict_equal(_read(target,path),_read(result,path)):
                        raise FrameworkError('plan_definition_reference_invalid','A move must retain the original base value')
            result=apply_definition_moves(result,moves)
        if strict_equal(result, target):
            # An unchanged historical draft is not silently upgraded to v3.
            return result
    else:
        if "replacements" in value or "base_version_id" in value or "design_contract" in value:
            raise FrameworkError("plan_revision_invalid", "Initial creation requires a complete Plan")
        result = deepcopy(value)
    if contract == PLAN_SOURCE_CONTRACT and target is None:
        from ..experiments.definition_refs import has_definition_refs
        if has_definition_refs(result):raise FrameworkError('plan_definition_reference_invalid','New references need a bound definition move')
        if result.get('requirement_interpretations'):
            raise FrameworkError('requirement_classification_invalid','New obligations use source classifications, not paraphrases')
    interpretations = result.get('requirement_interpretations', []) if contract == PLAN_REVISION_CONTRACT else []
    allowed_requirements = {item['requirement_id']:item for item in packet.get('plan_requirements', [])
                            if isinstance(item, dict) and item.get('requirement_id')}
    ids = [item.get('requirement_id') for item in interpretations]
    if len(ids) != len(set(ids)) or not set(ids) <= set(allowed_requirements):
        raise FrameworkError('plan_requirement_reference_invalid','Interpret each original supplied requirement at most once')
    if contract == PLAN_SOURCE_CONTRACT:
        from ..research.obligations import classify_source_requirement
        from .authoring import _reference_error
        unclassified = {key for key, requirement in allowed_requirements.items()
                        if not requirement.get('verification_stage')}
        classifications = result.get('requirement_classifications',[])
        declared = [item.get('requirement_id') for item in classifications]
        if not set(declared) <= unclassified or len(declared) != len(set(declared)):
            prefix = 'replacements.' if target is not None else ''
            raise _reference_error('requirement_classification_unbound',
                'Classify each exact unclassified original requirement at most once; retain already typed obligations unchanged',
                path=prefix + 'requirement_classifications', allowed=sorted(unclassified), actual=declared)
        for item in classifications:
            classify_source_requirement(allowed_requirements[item['requirement_id']],item)
    resources_changed = target is None or 'resource_requirements' in value.get('replacements',{})
    requirements = (PlanResourceRequirements.model_validate(result.get('resource_requirements'))
                    if contract == PLAN_REVISION_CONTRACT or resources_changed else PlanResourceRequirements())
    material = packet.get('experimental_materials', {})
    entries = material.get('resource_inventory', {}).get('entries', [])
    identities = {entry.get('id') for entry in entries}
    def reference_failure(message, path, allowed, actual):
        # Old schemas may have admitted this reference. Preserve their wire and
        # raw failure while using the original output's remaining correction slots.
        from .authoring import _reference_error
        return _reference_error('plan_resource_reference_invalid', message,
            path=('replacements.' if target is not None else '') + path,
            allowed=sorted(allowed), actual=actual)
    reference_errors = []
    for field in ('model_api', 'compute'):
        for index, need in enumerate(getattr(requirements, field)):
            permitted = {entry.get('id') for entry in entries if entry.get('kind') == need.kind}
            if not set(need.candidate_ids) <= permitted:
                reference_errors.append(reference_failure('Candidate resources must come from the actual supplied catalogue',
                    f'resource_requirements.{field}.{index}.candidate_ids', permitted, list(need.candidate_ids)))
    for index, need in enumerate(requirements.access):
        if need.resource_id not in identities:
            reference_errors.append(reference_failure('Access requirements must name supplied registered resources',
                f'resource_requirements.access.{index}.resource_id', identities, need.resource_id))
    if reference_errors:
        error = reference_errors[0]
        error.diagnostics['failures'] = [failure for issue in reference_errors
                                        for failure in issue.diagnostics['failures']]
        raise error
    resources = {entry['resource_id']: entry for entry in material.get('resources', []) if entry.get('status') == 'available'}
    retained = {(item['resource_id'],item['content_hash'],item['consumer']) for item in (target or {}).get('data', [])}
    for item in result.get('data', []):
        if (item.get('resource_id'),item.get('content_hash'),item.get('consumer')) in retained:
            continue
        resource = resources.get(item.get('resource_id'))
        if (not resource or resource.get('sha256') != item.get('content_hash')
                or item.get('consumer') not in resource.get('visibility', [])):
            raise FrameworkError('plan_resource_reference_invalid','Plan data must reference supplied content with its declared visibility')
    result['design_contract'] = 'plan-design/v2' if contract == PLAN_SOURCE_CONTRACT else 'plan-design/v1'
    parents = [item['version_id'] for item in packet.get('upstream', []) if item.get('kind') == 'proposal']
    if len(parents) != 1 or not packet.get('mandate_version'):
        raise FrameworkError('experiment_plan_binding_invalid','A changed Plan needs the original delegated Proposal and mandate')
    # A preparation authorization may supersede the Plan-only mandate.  The
    # program binds the new version to its frozen delegation, never model edits.
    result.update(proposal_version_id=parents[0], mandate_version=packet['mandate_version'],
                  rq_ids=deepcopy(packet['experimental_materials']['target_rq_ids']))
    return result
