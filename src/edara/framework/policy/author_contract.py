"""Formal Idea output bindings over the existing admitted-material packet.

The packet builder owns admission. This module shares its identifier set between
the author schema and consumer; it grants no evidence or qualification.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.output_contract import OutputContract, strict_equal
from ..execution.store import has_table, rows
from ..research.models import P2IdeaDraft


IDEA_AUTHOR_CONTRACT = "idea-evidence/v1"
PLAN_AUTHOR_CONTRACT = "experiment-plan-design/v2"


def configure_plan_packet(packet, *, base_version_id=None, retain_plan_eligible=False, version=None):
    from .plan_revision import configure_plan_packet as configure
    return configure(packet, base_version_id=base_version_id, retain_plan_eligible=retain_plan_eligible,
                     **({'version':version} if version else {}))

def keep_plan_payload(value, packet):
    target=packet.get('retain_plan_version')
    if not target or set(value)!={'keep_plan','plan_version_id','reason'} or value.get('keep_plan') is not True or value.get('plan_version_id')!=target or not isinstance(value.get('reason'),str) or len(value['reason'].strip())<3:
        raise FrameworkError('experiment_plan_binding_invalid','Retaining a Plan requires the exact delegated version and an explicit Designer reason')
    from .plan_revision import PLAN_EDIT_CONTRACTS
    if packet.get('author_contract_version') in PLAN_EDIT_CONTRACTS and packet.get('retain_plan_eligible') is not True:
        raise FrameworkError('experiment_plan_binding_invalid','An ineligible Plan cannot be retained as qualified')
    return value


def _flatten_nullable_anyof(node, *, defs=None):
    """Replace Pydantic nullable anyOf schemas (including nullable $ref) with Draft 2020-12 type lists."""
    if isinstance(node, dict):
        if (
            "anyOf" in node
            and isinstance(node["anyOf"], list)
            and len(node["anyOf"]) == 2
            and {"type": "null"} in node["anyOf"]
        ):
            other = next((item for item in node["anyOf"] if item != {"type": "null"}), None)
            if isinstance(other, dict):
                resolved = other
                if "$ref" in other and isinstance(defs, dict):
                    ref = str(other["$ref"])
                    if ref.startswith("#/$defs/"):
                        ref_name = ref[len("#/$defs/"):]
                        if ref_name in defs and isinstance(defs[ref_name], dict):
                            resolved = defs[ref_name]
                if "$ref" not in resolved and "type" in resolved and isinstance(resolved["type"], str):
                    merged = {k: _flatten_nullable_anyof(v, defs=defs) for k, v in node.items() if k != "anyOf"}
                    for k, v in resolved.items():
                        if k == "type":
                            merged["type"] = [v, "null"]
                        elif k == "enum":
                            merged["enum"] = [*v, None]
                        elif k == "title" and "title" in merged:
                            continue
                        else:
                            merged[k] = _flatten_nullable_anyof(v, defs=defs)
                    return merged
        return {k: _flatten_nullable_anyof(v, defs=defs) for k, v in node.items()}
    if isinstance(node, list):
        return [_flatten_nullable_anyof(item, defs=defs) for item in node]
    return node


def _strip_schema_annotations(node, *, in_map=False):
    """Remove verbose Pydantic title/description schema annotations while preserving property names."""
    if isinstance(node, dict):
        if in_map:
            return {k: _strip_schema_annotations(v, in_map=False) for k, v in node.items()}
        out = {}
        for k, v in node.items():
            if k in {"title", "description"}:
                continue
            out[k] = _strip_schema_annotations(v, in_map=(k in {"properties", "$defs", "definitions"}))
        return out
    if isinstance(node, list):
        return [_strip_schema_annotations(item, in_map=False) for item in node]
    return node


def _prune_unused_defs(schema):
    """Drop $defs entries that are no longer referenced after nullable $ref flattening."""
    defs = schema.get("$defs")
    if not isinstance(defs, dict) or not defs:
        return schema
    used: set[str] = set()

    def collect(node):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                name = ref[len("#/$defs/"):]
                if name not in used and name in defs:
                    used.add(name)
                    collect(defs[name])
            for k, v in node.items():
                if k != "$defs":
                    collect(v)
        elif isinstance(node, list):
            for item in node:
                collect(item)

    collect(schema)
    kept = {k: v for k, v in defs.items() if k in used}
    if kept:
        schema["$defs"] = kept
    else:
        schema.pop("$defs", None)
    return schema


def plan_output_schema(packet):
    """The author and its consumer share exact task scope, not execution grants."""
    from ..experiments.models import ExperimentPlan
    from .plan_revision import PLAN_REVISION_CONTRACT, PLAN_SOURCE_CONTRACT, PLAN_EDIT_CONTRACTS, LOCKED_FIELDS, POLICY_REASONS, resource_schema, classification_requirement_ids
    parents = [p["version_id"] for p in packet.get("upstream", []) if p.get("kind") == "proposal"]
    selected = packet.get("experimental_materials", {}).get("target_rq_ids", [])
    version = packet.get("author_contract_version")
    if (version not in {PLAN_AUTHOR_CONTRACT, *PLAN_EDIT_CONTRACTS} or len(parents) != 1
            or not packet.get("mandate_version") or not selected or len(set(selected)) != len(selected)
            or not set(selected) <= set(packet.get("topic", {}).get("scope_rq_ids", []))):
        raise FrameworkError("author_contract_invalid", "Plan design requires its exact Proposal, mandate and nonempty authorized question subset")
    raw_schema = ExperimentPlan.model_json_schema()
    schema = _flatten_nullable_anyof(raw_schema, defs=raw_schema.get("$defs"))
    # This marker is issued by the consumer, never an author-controlled field.
    schema['properties'].pop('design_contract', None)
    if version != PLAN_REVISION_CONTRACT:
        schema['properties'].pop('requirement_interpretations', None)
        for name in ('RequirementInterpretation', 'RequirementInterpretationPart'):
            schema.get('$defs', {}).pop(name, None)
    if version != PLAN_SOURCE_CONTRACT:
        schema['properties'].pop('requirement_classifications', None)
        for name in ('RequirementClassification', 'RequirementSourcePart'):
            schema.get('$defs', {}).pop(name, None)
    schema["properties"]["proposal_version_id"] = {"const": parents[0]}
    schema["properties"]["mandate_version"] = {"const": packet["mandate_version"]}
    schema["properties"]["rq_ids"] = {"type": "array", "items": {"enum": sorted(selected)},
        "uniqueItems": True, "minItems": len(selected), "maxItems": len(selected)}
    keep_eligible = bool(
        packet.get('retain_plan_version')
        and (version not in PLAN_EDIT_CONTRACTS or packet.get('retain_plan_eligible') is True)
    )
    if version in PLAN_EDIT_CONTRACTS:
        resource = resource_schema(packet)
        schema.setdefault('$defs', {}).update(resource.pop('$defs', {}))
        schema['properties']['resource_requirements'] = resource
        requirement_ids = sorted({item['requirement_id'] for item in packet.get('plan_requirements', [])
                                  if isinstance(item, dict) and item.get('requirement_id')})
        if version == PLAN_SOURCE_CONTRACT:
            requirement_ids = classification_requirement_ids(packet)
        requirement_type = 'RequirementClassification' if version == PLAN_SOURCE_CONTRACT else 'RequirementInterpretation'
        schema['$defs'][requirement_type]['properties']['requirement_id'] = (
            {'type': 'string', 'enum': requirement_ids} if requirement_ids else False)
        if packet.get('target') is not None:
            base = packet.get('base_version_id')
            if not isinstance(base, str) or not base:
                raise FrameworkError('author_contract_invalid', 'A Plan revision must name its exact base version')
            fields = {key: value for key, value in schema['properties'].items() if key not in LOCKED_FIELDS}
            properties = {
                'base_version_id': {'const': base},
                'replacements': {
                    'type': 'object',
                    'properties': fields,
                    'minProperties': 0 if version == PLAN_SOURCE_CONTRACT else 1,
                    'additionalProperties': False,
                },
                'reason': {'type': 'string', 'minLength': 3},
                'needs_policy': {'enum': list(POLICY_REASONS)},
            }
            if version == PLAN_SOURCE_CONTRACT:
                properties['definition_moves'] = {
                    'type': 'array',
                    'minItems': 1,
                    'items': {
                        'type': 'object',
                        'properties': {
                            'source': {'type': 'string', 'pattern': '^/'},
                            'target': {'type': 'string', 'pattern': '^/'},
                            'uses': {'type': 'array', 'items': {'type': 'string', 'pattern': '^/'}, 'uniqueItems': True},
                        },
                        'required': ['source', 'target', 'uses'],
                        'additionalProperties': False,
                    },
                }
            if keep_eligible:
                properties['keep_plan'] = {'const': True}
                properties['plan_version_id'] = {'const': packet['retain_plan_version']}
            schema = {
                'type': 'object',
                'properties': properties,
                'required': ['reason'] if keep_eligible else ['base_version_id', 'reason'],
                'additionalProperties': False,
                '$defs': schema.get('$defs', {}),
            }
    if keep_eligible and not (version in PLAN_EDIT_CONTRACTS and packet.get('target') is not None):
        schema['properties']['keep_plan'] = {'const': True}
        schema['properties']['plan_version_id'] = {'const': packet['retain_plan_version']}
        schema['properties']['reason'] = {'type': 'string', 'minLength': 3}
        schema['required'] = ['reason']
    schema = _flatten_nullable_anyof(schema, defs=schema.get("$defs"))
    schema = _prune_unused_defs(schema)
    schema = _strip_schema_annotations(schema)
    return OutputContract(role="policy_author_experiment_plan", schema=schema,
        semantic_validator=version).model_dump(mode="json", by_alias=True)["schema"]


def idea_evidence_ids(packet):
    return tuple(sorted({item["evidence_id"] for item in packet.get("evidence", [])
                         if isinstance(item, dict) and isinstance(item.get("evidence_id"), str)
                         and item["evidence_id"]}))


def idea_output_schema(packet):
    if packet.get("author_contract_version") != IDEA_AUTHOR_CONTRACT:
        raise FrameworkError("author_contract_invalid", "A new formal Idea needs the explicit supported author contract")
    permitted = idea_evidence_ids(packet)
    if not permitted:
        raise FrameworkError("body_evidence_required", "A formal Idea requires admitted body evidence in its packet")
    schema = P2IdeaDraft.model_json_schema()
    gaps = sorted({item["id"] for item in packet.get("materials", [])
                   if isinstance(item, dict) and item.get("kind") == "gap"
                   and isinstance(item.get("id"), str) and item["id"]})
    if gaps:
        schema["properties"]["gap_id"] = {"type": "string", "enum": gaps}
    schema["properties"]["evidence_ids"] = {"type": "array", "minItems": 1,
                                            "items": {"type": "string", "enum": list(permitted)}}
    schema["required"] = [*schema.get("required", []), "evidence_ids"]
    portfolio = packet.get("idea_portfolio") or {}
    allowed_operators = portfolio.get("allowed_operators")
    if allowed_operators:
        schema["properties"]["operator"] = {
            "type": "string",
            "enum": list(allowed_operators),
        }
    # Use the same closed representation shown on the effective provider wire.
    return OutputContract(role="policy_author_idea", schema=schema,
        semantic_validator=IDEA_AUTHOR_CONTRACT).model_dump(mode="json", by_alias=True)["schema"]


def validate_idea_evidence(payload, packet):
    citations = payload.get("evidence_ids")
    if not citations:
        raise FrameworkError("body_evidence_required", "A formal Idea must cite at least one admitted body evidence item")
    if not set(citations) <= set(idea_evidence_ids(packet)):
        raise FrameworkError("evidence_not_allowed", "The author cited evidence outside the delegated packet")


def original_author_request(conn, *, job_id, kind, system, packet):
    """Reuse this slot's original wire only after checking all scientific input.

    Like saved-selection replay and archived mandatory-read bindings, schema
    evolution cannot authorize substitution of another scientific request.
    """
    if kind == "idea" and packet.get("author_contract_version") != IDEA_AUTHOR_CONTRACT:
        raise FrameworkError("author_contract_invalid", "Unknown or missing formal Idea author contract")
    if not has_table(conn, "execution_operations"):
        return None
    op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
    if has_table(conn, "execution_continuations"):
        continuation = " OR EXISTS (SELECT 1 FROM execution_continuations x WHERE x.operation_id=o.operation_id AND x.job_id=?)"
    elif has_table(conn, "execution_commands"):
        continuation = (" OR EXISTS (SELECT 1 FROM execution_commands x WHERE x.kind='operation_continuation' "
                        "AND json_extract(x.result_json,'$.operation_id')=o.operation_id "
                        "AND json_extract(x.result_json,'$.job_id')=?)")
    else:
        continuation = ""
    arguments = ("policy_author_" + kind, job_id, job_id) if continuation else ("policy_author_" + kind, job_id)
    if "kind" in op_cols:
        saved = rows(conn, "SELECT o.request_json FROM execution_operations o "
                     "WHERE o.kind=? AND (o.job_id=?" + continuation + ")", arguments)
    else:
        saved = []
    if len(saved) > 1:
        raise FrameworkError("operation_identity_conflict", "One author slot has multiple original operations")
    if not saved:
        return None
    request = json.loads(saved[0]["request_json"])
    try:
        original = json.loads(request["user"])
    except (KeyError, TypeError, ValueError) as error:
        raise FrameworkError("operation_identity_conflict", "Original author packet is not verifiable") from error
    from .plan_revision import PLAN_EDIT_CONTRACTS
    if not isinstance(original, dict) or original.get("author_contract_version") not in {None, IDEA_AUTHOR_CONTRACT, PLAN_AUTHOR_CONTRACT, *PLAN_EDIT_CONTRACTS}:
        raise FrameworkError("author_contract_invalid", "Original author contract is unsupported")
    current = json.loads(json.dumps(packet, ensure_ascii=False))
    def science(value):
        value = {key: item for key, item in value.items()
                 if key not in {"output_schema", "author_contract_version", "authoring_guidance", "resource_reference_contract",
                                "requirement_classification_contract", "plan_field_guidance_version", "field_ownership",
                                "preflight_diagnostics", "design_preservation_protocol", "coupled_revision_fields"}}
        # These fields are a current read projection, not changes to the frozen task.
        value["problems"] = [{k: v for k, v in problem.items()
                              if k not in {"feedback", "applicability", "blocking_current", "status"}}
                             for problem in value.get("problems", [])]
        return value
    from .authoring import AUTHOR_SYSTEM, GROUNDED_AUTHOR_SYSTEM
    if request.get("system") not in {system, AUTHOR_SYSTEM, GROUNDED_AUTHOR_SYSTEM} or not strict_equal(science(original), science(current)):
        raise FrameworkError("operation_identity_conflict", "Original author task, evidence or requirements differ from this request")
    return request
