"""Output contracts for the existing consumers, bound to their actual input packet.

These schemas validate representation. Scientific acceptance and reference checks
remain with the original stage consumer; a valid rejection is a valid response.
"""
from __future__ import annotations

import json
from copy import deepcopy
from importlib import import_module

from ..domain.contracts import FrameworkError
from .output_contract import AUTHOR_DRAFT_ROLES, CANDIDATE_COMPARISON_ROLES, SOURCE_DRAFT_ROLES, OutputContract

SOURCE_RELATION_PROTOCOL = "source-relation-draft/v2"


_MODELS = {
    "atomize": ("p1a.models", "AtomizerOutput"),
    "link": ("p1a.models", "LinkerOutput"),
    "edge_critic": ("research.models", "EdgeCriticOutput"),
    "edge_critic_batch": ("research.models", "EdgeCriticOutput"),
    "atom_evidence_relations": ("research.models", "AtomEvidenceRelationOutput"),
    "atom_evidence_sections": ("p1a.agents", "TargetSectionSelection"),
    "p3_editor": ("research.models", "ProposalDraft"),
    "topic_plan": ("topic.models", "TopicBrief"),
    "topic_plan_v2": ("topic.models", "StartupBriefV2"),
    "startup_audit": ("policy.bootstrap", "StartupAudit"),
    "coverage": ("topic.models", "CoverageAssessment"),
    "implementation": ("experiments.models", "ImplementationBundle"),
    "preparation_step": ("experiments.preparation", "PreparationStep"),
    "reference_analyst": ("experiments.models", "ReferenceImplementation"),
    "p4b_generate": ("research.models", "ProposalDraft"),
    "entailment_verify": ("p1a.entailment", "EntailmentBatchOutput"),
    "contracrow_extract": ("research.ideation", "ContraCrowOutput"),
    "p2_divergent_ideation": ("research.models", "P2IdeaDraft"),
    "divergent_ideation": ("research.models", "P2IdeaDraft"),
    "p2_pairwise_elo": ("research.ideation", "PairwiseMatchOutput"),
    "pairwise_elo": ("research.ideation", "PairwiseMatchOutput"),
    "p2_evolve_candidate": ("research.models", "P2IdeaDraft"),
    "evolution_refine": ("research.models", "P2IdeaDraft"),
}
_AUTHORS = {
    "idea": ("research.models", "P2IdeaDraft"), "method": ("research.models", "MethodDraft"),
    "proposal": ("research.models", "ProposalDraft"),
    "experiment_plan": ("experiments.models", "ExperimentPlan"),
    "result_assessment": ("experiments.models", "ResultAssessment"),
    "study_synthesis": ("experiments.models", "StudySynthesis"),
}


def _model(module, name):
    return getattr(import_module("edara.framework." + module), name).model_json_schema()


def _object(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required, "additionalProperties": False}


def _strings(values=None, *, minimum=0):
    item = {"type": "string", "minLength": 1}
    if values is not None:
        item = {"type": "string", "enum": list(values)} if values else False
    return {"type": "array", "items": item, "minItems": minimum}


def _exact_assessments(schema, model, field, identities):
    """One result per supplied identity, regardless of output ordering or prose."""
    schema["$defs"][model]["properties"][field] = {"type": "string", "enum": identities}
    schema["properties"]["assessments"].update(minItems=len(identities), maxItems=len(identities))
    schema["required"] = ["assessments"]


def _merge_flat_schemas(nodes):
    """Merge compatible flat object schemas without oneOf/anyOf wrappers."""
    if all(isinstance(n, dict) and (n.get("type") == "object" or "properties" in n) for n in nodes):
        keys = []
        for n in nodes:
            for k in n.get("properties", {}):
                if k not in keys:
                    keys.append(k)
        merged_props = {}
        for k in keys:
            present = [n["properties"][k] for n in nodes if k in n.get("properties", {})]
            if len(present) == 1:
                merged_props[k] = deepcopy(present[0])
            elif all(isinstance(p, dict) and "enum" in p for p in present):
                vals = []
                for p in present:
                    for v in p["enum"]:
                        if v not in vals:
                            vals.append(v)
                base_type = present[0].get("type")
                merged_props[k] = {**({"type": base_type} if base_type else {}), "enum": vals}
            elif all(isinstance(p, dict) and "const" in p for p in present):
                vals = []
                for p in present:
                    if p["const"] not in vals:
                        vals.append(p["const"])
                merged_props[k] = {"const": vals[0]} if len(vals) == 1 else {"enum": vals}
            elif all(isinstance(p, dict) and (p.get("type") == "object" or "properties" in p) for p in present):
                merged_props[k] = _merge_flat_schemas(present)
            elif all(p == present[0] for p in present[1:]):
                merged_props[k] = deepcopy(present[0])
            else:
                merged_props[k] = {"type": "object", "additionalProperties": True}
        req = [k for k in nodes[0].get("required", []) if all(k in n.get("required", []) for n in nodes[1:])]
        add_props = False if all(n.get("additionalProperties") is False for n in nodes) else True
        return {"type": "object", "properties": merged_props, "required": req, "additionalProperties": add_props}
    return deepcopy(nodes[0])


def _union(branches):
    """Hoist local definitions and flatten union branches into one flat schema."""
    definitions, result = {}, []
    for index, original in enumerate(branches):
        branch = deepcopy(original)
        defs = branch.pop("$defs", {})
        names = {key: f"branch{index}_{key}" for key in defs}

        def rewrite(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key == "$ref" and isinstance(item, str) and item.startswith("#/$defs/"):
                        value[key] = "#/$defs/" + names[item[len("#/$defs/"):]]
                    else:
                        rewrite(item)
            elif isinstance(value, list):
                for item in value:
                    rewrite(item)
        rewrite(branch)
        for key, value in defs.items():
            rewrite(value)
            definitions[names[key]] = value
        result.append(branch)
    merged = deepcopy(result[0]) if len(result) == 1 else _merge_flat_schemas(result)
    if definitions:
        merged["$defs"] = definitions
    return merged


def _selection(packet):
    raise FrameworkError("output_contract_missing", "Legacy policy_selection offer contract is retired in v2")


def _review(packet, arbiter, *, field_references=True):
    from ..research.models import TRANSITIONS
    from ..research.reviews import _evidence_ids, _valid_ref
    material = packet["packet"]
    criteria = packet["disputed_criteria"] if arbiter else material["required_criteria"]
    evidence = sorted(_evidence_ids(material))
    evidence_set = set(evidence)
    refs = set(evidence)

    def visit(value, path=""):
        if path and _valid_ref("packet:" + path, material, evidence_ids=evidence_set):
            refs.add("packet:" + path)
        if isinstance(value, dict):
            for key, item in value.items():
                visit(item, path + "/" + key.replace("~", "~0").replace("/", "~1"))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, path + "/" + str(index))
    visit(material)
    items = {}
    for criterion in criteria:
        if arbiter:
            item = _object({"decision": {"enum": ["upheld", "dismissed", "unresolved"]},
                            "reason": {"type": "string", "minLength": 1},
                            "evidence_refs": _strings(sorted(refs))})
        else:
            item = _object({"verdict": {"enum": ["pass", "partial", "insufficient", "misaligned"]},
                            "reason": {"type": "string", "minLength": 1},
                            "evidence_ids": _strings(evidence), "required_changes": _strings()})
            if field_references:
                from ..research.references import finding_reference_domains
                allowed, _ = finding_reference_domains(material, criterion,
                    evidence_ids=evidence_set, packet_refs=refs)
                item['properties']['evidence_ids'] = _strings(sorted(allowed))
            if criterion.startswith("review_output:"):
                item["properties"]["review_refs"] = _strings([key for key in material["required_criteria"] if not key.startswith("review_output:")])
                item["properties"]["artifact_refs"] = _strings(sorted(ref for ref in refs if ref.startswith("packet:/target/payload/")))
                item["required"].extend(["review_refs", "artifact_refs"])
            if (material.get('change_context') or {}).get('protocol') == 'review-field-changes/v1':
                item['properties']['artifact_refs'] = _strings(sorted(ref for ref in refs if ref.startswith('packet:/target/payload/')))
                if 'artifact_refs' not in item['required']:
                    item['required'].append('artifact_refs')
            from ..research.rubrics import check_for as rubric_for, properties as rubric_properties
            if rubric_for(material, criterion):
                item['properties']['rubric'] = rubric_properties(material, criterion=criterion)
                item['properties']['artifact_refs'] = _strings(sorted(ref for ref in refs
                    if ref.startswith(('packet:/target/payload/', 'packet:/upstream/'))), minimum=1)
                item['required'] = list(dict.fromkeys([*item['required'], 'rubric', 'artifact_refs']))
        items[criterion] = item
    properties = {"items": _object(items)}
    if not arbiter:
        transitions = list(TRANSITIONS.values())
        future = transitions[transitions.index(TRANSITIONS[material["target"]["kind"]]) + 1:]
        limit = _object({
            "text": {"type": "string", "minLength": 3},
            "required_by": {"enum": future} if future else False,
            "evidence_refs": _strings(sorted(refs), minimum=1)})
        from ..research.rubrics import staged
        if material.get('review_purpose') == 'plan_design/v1' or staged(material):
            limit['properties']['verification_stage'] = {'enum': ['design', 'preparation', 'execution']}
            limit['required'].append('verification_stage')
            ready = ['plan_to_execution'] if material['target']['kind'] == 'experiment_plan' else []
            limit['properties']['required_by'] = {'enum': list(dict.fromkeys([*ready, *future]))} if ready or future else False
        if staged(material):
            limit['properties']['responsible_version'] = {'enum': [v['version_id'] for v in
                [material['target'], *material.get('upstream', [])]]}
            limit['required'].append('responsible_version')
        properties["carried_limits"] = {"type": "array", "items": limit}
    from ..research.repair_routing import DESIGN_PROTOCOLS, FIELD_BOUND_PROTOCOLS, FIELD_DIRECTORY_PROTOCOLS, PROTOCOLS as ROUTING_PROTOCOLS
    routing_proto = material.get('review_routing_protocol')
    if not arbiter and routing_proto in ROUTING_PROTOCOLS:
        versions = [v['version_id'] for v in [material['target'], *material.get('upstream', [])]]
        blocker = _object({
            "criterion": {"type": "string", "minLength": 1},
            "action": {"enum": [
                "plan_local", "evidence_search", "external_limit",
                "upstream_change", "user_scope",
            ]},
            "responsible_version": {"enum": versions},
            "affected_fields": _strings(minimum=1),
            "conflict_refs": _strings(sorted(refs), minimum=1),
            "reason": {"type": "string", "minLength": 3},
        })
        if routing_proto in DESIGN_PROTOCOLS:
            blocker['properties']['epistemic_status'] = {'enum':['fact','inference','hypothesis','design_requirement']}
            blocker['properties']['verification_stage'] = {'const':'design'}
            blocker['required'].extend(['epistemic_status','verification_stage'])
        if routing_proto in FIELD_BOUND_PROTOCOLS:
            from ..policy.reopening import editable_fields
            blocker['properties']['affected_fields'] = _strings(sorted(set().union(*(
                editable_fields(v['kind']) for v in [material['target'], *material.get('upstream', [])]))), minimum=1)
        if routing_proto in FIELD_DIRECTORY_PROTOCOLS:
            from ..research.repair_routing import field_directory
            blocker['properties']['criterion'] = {"enum": material['required_criteria']}
            blocker['properties']['affected_fields'] = _strings(sorted({
                field for fields in field_directory(material).values() for field in fields}), minimum=1)
        properties["repair_routing"] = _object({
            "protocol": {"const": material["review_routing_protocol"]},
            "blockers": {"type": "array", "items": blocker},
        })
    return _hoist_repeated_schema_defs(_object(properties, ["items", *(['repair_routing']
        if routing_proto in DESIGN_PROTOCOLS and not arbiter else [])]))


def _hoist_repeated_schema_defs(schema: dict) -> dict:
    """Hoist repeated enum subschemas and identical criterion item schemas into $defs.

    Preserves exact Draft 2020-12 JSON Schema validation semantics while avoiding
    O(criteria * references) inline enum duplication in wire prompts.
    """
    from .store import canonical
    root = deepcopy(schema)
    defs = dict(root.get("$defs") or {})

    enum_counts: dict[str, int] = {}

    def count_enums(node):
        if isinstance(node, dict):
            if "enum" in node and len(canonical(node)) >= 120:
                encoded = canonical(node)
                enum_counts[encoded] = enum_counts.get(encoded, 0) + 1
            for key, child in node.items():
                if key != "$defs":
                    count_enums(child)
        elif isinstance(node, list):
            for child in node:
                count_enums(child)

    count_enums(root)
    enum_map: dict[str, str] = {}
    for idx, (encoded, count) in enumerate(
        sorted(enum_counts.items(), key=lambda pair: (-(pair[1] - 1) * len(pair[0]), pair[0]))
    ):
        if count >= 2:
            name = f"enum_{idx}"
            while name in defs:
                name += "_"
            defs[name] = json.loads(encoded)
            enum_map[encoded] = name

    def replace_enums(node):
        if isinstance(node, dict):
            encoded = canonical(node)
            if encoded in enum_map:
                return {"$ref": f"#/$defs/{enum_map[encoded]}"}
            return {key: (child if key == "$defs" else replace_enums(child)) for key, child in node.items()}
        if isinstance(node, list):
            return [replace_enums(child) for child in node]
        return node

    if enum_map:
        root = replace_enums(root)

    item_props = (root.get("properties") or {}).get("items", {}).get("properties")
    if isinstance(item_props, dict):
        item_counts: dict[str, int] = {}
        for child in item_props.values():
            encoded = canonical(child)
            if len(encoded) >= 200:
                item_counts[encoded] = item_counts.get(encoded, 0) + 1
        item_map: dict[str, str] = {}
        for idx, (encoded, count) in enumerate(
            sorted(item_counts.items(), key=lambda pair: (-(pair[1] - 1) * len(pair[0]), pair[0]))
        ):
            if count >= 2:
                name = f"criterion_{idx}"
                while name in defs:
                    name += "_"
                defs[name] = json.loads(encoded)
                item_map[encoded] = name
        if item_map:
            for key, child in list(item_props.items()):
                encoded = canonical(child)
                if encoded in item_map:
                    item_props[key] = {"$ref": f"#/$defs/{item_map[encoded]}"}

    if defs:
        root["$defs"] = defs
    return root


def _alignment(kind, packet):
    schema = _model("topic.review", "AlignmentReview")
    rq_ids = packet.get("allowed_rq_ids", [])
    schema["properties"]["rq_coverage"] = _object({key: {"enum": ["direct", "partial", "missing"]}
                                                  for key in rq_ids}, [])
    fields = {"code": {"type": "string"}, "message": {"type": "string"}}
    if kind == "topic_alignment":
        fields["rq_id"] = {"type": "string", "enum": rq_ids} if rq_ids else False
    elif kind == "claim_alignment":
        fields["claim_index"] = {"type": "integer", "minimum": 0}
    schema["properties"]["findings"] = {"type": "array", "items": _object(fields)}
    return schema


CROSS_REVIEW_BATCH_PROTOCOL = "cross-relation-review-batch/v1"
CROSS_REVIEW_MAX_ITEMS = 4


def batch_schema(packet):
    """Keyed judgments make missing-field recovery retain every completed item."""
    from ..domain.review_packet import ReviewPacket
    from ..research.models import EdgeCriticOutput
    from .store import canonical

    items = packet.get("items", {})
    if (
        packet.get("protocol") != CROSS_REVIEW_BATCH_PROTOCOL
        or not isinstance(items, dict)
        or not 1 <= len(items) <= CROSS_REVIEW_MAX_ITEMS
    ):
        raise FrameworkError("cross_review_input_invalid", "A review batch requires one to four bound packets")
    targets = set()
    for identity, value in items.items():
        bound = ReviewPacket.model_validate(value)
        artifact = bound.artifact
        if bound.target_kind != "cross_relation" or artifact["relation"]["edge_id"] != identity:
            raise FrameworkError("cross_review_input_invalid", "Each judgment must bind its original relation packet")
        targets.add(canonical(artifact["evidence_target"]))
    if len(targets) != 1:
        raise FrameworkError("cross_review_input_invalid", "Relations cannot cross target scopes")
    item = EdgeCriticOutput.model_json_schema()
    definitions = item.pop("$defs", {})
    return {
        "type": "object",
        "properties": {
            "assessments": {
                "type": "object",
                "properties": {identity: item for identity in items},
                "required": list(items),
                "additionalProperties": False,
            }
        },
        "required": ["assessments"],
        "additionalProperties": False,
        "$defs": definitions,
    }


def _card():
    return _model("research.models", "ExperimentCard")


def preparation_output_schema(packet):
    """Freeze the original preparation task and tool shapes, not new authority."""
    if packet.get('task_runtime')=='preparation-task/v2' and packet.get('output_schema_frozen') is True:
        return deepcopy(packet['output_schema'])
    system_owned = packet.get('responsibility_policy') == 'system-preparation/v1'
    task_runtime=packet.get('task_runtime')=='preparation-task/v2'
    schema = _model('experiments.preparation', 'PreparationStepV3' if task_runtime else 'PreparationStepV2' if system_owned else 'PreparationStep')
    tools = packet.get('tool_schemas', {})
    from ..experiments.preparation_tools import TOOLS
    if task_runtime:
        from ..experiments.drafts import TOOLS as DRAFT_TOOLS
        TOOLS={**TOOLS,**DRAFT_TOOLS}
    stages = {'submit_implementation', 'run_preflight', 'verify_implementation',
              'read_preparation_result', 'needs_resources', 'finish'}
    if system_owned:
        stages.add('needs_design')
    if (packet.get('protocol') != 'experiment-preparation/v1' or not isinstance(packet.get('plan_version_id'), str)
            or not isinstance(packet.get('plan'), dict) or not isinstance(tools, dict)
            or not set(tools) <= set(TOOLS)):
        raise FrameworkError('output_contract_missing', 'Preparation requires its exact original Plan and declared tools')
    actions = sorted(set(tools) | stages)
    schema['properties']['action'] = {'type': 'string', 'enum': actions}
    implementation_type='ImplementationSubmission' if task_runtime else 'ImplementationBundle'
    implementation = schema['$defs'][implementation_type]
    implementation['properties']['plan_version_id'] = {'const': packet['plan_version_id']}

    def embed(original, prefix):
        value = deepcopy(original); definitions = value.pop('$defs', {})
        names = {key: prefix + '_' + key for key in definitions}
        def rewrite(node):
            if isinstance(node, dict):
                for key, item in node.items():
                    if key == '$ref' and item.startswith('#/$defs/'):
                        node[key] = '#/$defs/' + names[item[len('#/$defs/'):]]
                    else:
                        rewrite(item)
            elif isinstance(node, list):
                for child in node: rewrite(child)
        rewrite(value)
        for key, item in definitions.items():
            rewrite(item); schema['$defs'][names[key]] = item
        return value

    needs = embed(_model('experiments.catalog', 'ResourceNeed'), 'preparation_need')
    needs['properties']['minimum']['additionalProperties'] = {'type': 'number', 'minimum': 0}
    if not system_owned:
        schema['properties']['requirements'] = {'type': 'array', 'items': needs}
    return schema


def contract_for_call(kind: str, user: str) -> OutputContract:
    """Resolve a known role; never infer scientific output fields from prose."""
    try:
        packet = json.loads(user)
    except (TypeError, ValueError):
        packet = {}
    if not isinstance(packet, dict):
        packet = {}
    from ..topic.scope_audit import PROTOCOLS as SCOPE_AUDIT_PROTOCOLS
    scoped_startup_audit = kind == 'startup_audit' and packet.get('scope_audit_protocol') in SCOPE_AUDIT_PROTOCOLS
    metadata = {}
    core_roles = {'topic_core_sources_draft':'core_sources_draft','topic_core_sources_review':'core_sources_review',
                  'topic_paper_selection':'paper_selection','topic_core_draft':'core_draft',
                  'topic_core_review':'core_review','topic_core_exploration':'core_exploration'}
    if kind in core_roles:
        raise FrameworkError("output_contract_missing", f"Retired topic-core output contract role: {kind}")
    elif kind in _MODELS:
        schema = _model(*_MODELS[kind])
        if scoped_startup_audit:
            schema = _model('policy.bootstrap', 'StartupScopeAudit')
        if kind == "edge_critic_batch":
            schema = batch_schema(packet)
            metadata["protocol"] = packet["protocol"]
        if kind == "link" and packet.get("protocol") == SOURCE_RELATION_PROTOCOL:
            endpoints = {}
            for name in ("atoms", "statements"):
                values = packet.get(name)
                if (not isinstance(values, list) or not values or
                        any(not isinstance(item, dict) or not isinstance(item.get("evidence_id"), str)
                            or not item["evidence_id"] for item in values)):
                    raise FrameworkError("source_relation_input_invalid", "Source relation inputs need typed evidence identities")
                endpoints[name] = [item["evidence_id"] for item in values]
                if len(endpoints[name]) != len(set(endpoints[name])):
                    raise FrameworkError("source_relation_input_invalid", "Source relation input identities must be unique")
            if set(endpoints["atoms"]) & set(endpoints["statements"]):
                raise FrameworkError("source_relation_input_invalid", "Atoms and statements must have distinct identities")
            fields = schema["$defs"]["RelationDraft"]["properties"]
            fields["atom_id"] = {"type": "string", "enum": endpoints["atoms"]}
            fields["statement_id"] = {"type": "string", "enum": endpoints["statements"]}
        if kind == "atomize" and packet.get("evidence_target") is not None:
            bounds = packet["evidence_target"]["limits"]
            schema["properties"]["atoms"]["maxItems"] = bounds["max_atoms_per_section"]
            schema["properties"]["statements"]["maxItems"] = bounds["max_statements_per_section"]
        if kind == "entailment_verify" and isinstance(packet.get("items"), list) and packet["items"]:
            ids = [
                str(item["evidence_id"])
                for item in packet["items"]
                if isinstance(item, dict) and isinstance(item.get("evidence_id"), str) and item["evidence_id"]
            ]
            if ids:
                schema["$defs"]["EntailmentCheck"]["properties"]["evidence_id"] = {"type": "string", "enum": ids}
                schema["properties"]["checks"]["minItems"] = len(ids)
                schema["properties"]["checks"]["maxItems"] = len(ids)
        if kind in {"p2_divergent_ideation", "divergent_ideation", "p2_evolve_candidate", "evolution_refine"}:
            from ..policy.author_contract import _flatten_nullable_anyof
            for opt_key in ("gap_id", "operator"):
                if opt_key in schema.get("required", ()):
                    schema["required"].remove(opt_key)
            schema = _flatten_nullable_anyof(schema)
        if kind == "atom_evidence_sections":
            schema["properties"]["section_ids"].update(maxItems=packet["max_sections"], uniqueItems=True)
            schema["properties"]["section_ids"]["items"] = {"enum": [item["section_id"] for item in packet["sections"]]}
        if kind == "atom_evidence_relations":
            field = "evidence_id"
            candidates = packet.get("candidates")
            if (not isinstance(candidates, list) or not candidates or
                    any(not isinstance(item, dict) or not isinstance(item.get(field), str)
                        or not item[field] for item in candidates)):
                raise FrameworkError("source_relation_input_invalid", "Source drafts need explicit candidate identities")
            ids = [item[field] for item in candidates]
            if len(ids) != len(set(ids)) or packet.get("target_atom", {}).get("evidence_id") in ids:
                raise FrameworkError("source_relation_input_invalid", "Source candidates must be distinct and exclude any target")
            _exact_assessments(schema, "AtomEvidenceRelation", field, ids)
        if kind == 'preparation_step' and packet.get('protocol') == 'experiment-preparation/v1':
            schema = preparation_output_schema(packet)
            metadata.update(protocol=packet['protocol'], plan_version_id=packet['plan_version_id'])
    elif kind.startswith("policy_author_") and kind[len("policy_author_"):] in _AUTHORS:
        if kind == "policy_author_idea":
            from ..policy.author_contract import idea_output_schema, IDEA_AUTHOR_CONTRACT
            schema = idea_output_schema(packet)
            metadata["author_contract_version"] = IDEA_AUTHOR_CONTRACT
        elif kind == "policy_author_experiment_plan":
            from ..policy.author_contract import PLAN_AUTHOR_CONTRACT, plan_output_schema
            from ..policy.plan_revision import PLAN_REVISION_CONTRACT
            if packet.get("author_contract_version") in {PLAN_AUTHOR_CONTRACT, PLAN_REVISION_CONTRACT, 'experiment-plan-design/v4'}:
                schema = plan_output_schema(packet)
                metadata["author_contract_version"] = packet['author_contract_version']
            else:
                schema = _model(*_AUTHORS["experiment_plan"])
                schema['properties'].pop('design_contract', None)
                schema['properties'].pop('requirement_interpretations', None)
                schema['properties'].pop('requirement_classifications', None)
                for name in (
                    'RequirementInterpretation',
                    'RequirementInterpretationPart',
                    'RequirementClassification',
                    'RequirementClassificationPart',
                ):
                    schema.get('$defs', {}).pop(name, None)
        else:
            schema = _model(*_AUTHORS[kind[len("policy_author_"):]])
        from ..research.design_oversight import is_oversight
        if (is_oversight(packet.get('design_oversight_protocol'))
                and packet.get('base_version_id') and kind != 'policy_author_experiment_plan'):
            schema = packet['output_schema']

    elif kind == "policy_selection":
        schema = _selection(packet)
        if packet.get("packet_version"):
            metadata["packet_version"] = packet["packet_version"]
    elif kind == "policy_audit":
        schema = packet.get("output_schema")
        if not isinstance(schema, dict) or not schema.get("properties"):
            raise FrameworkError("output_contract_missing", "Audit packet has no declared output schema")
        metadata = {"protocol": packet["protocol"]}
    elif kind == "research_candidate_comparator":
        from ..research.candidate_comparison import output_schema
        schema = output_schema(packet)
        metadata["protocol"] = "candidate-comparison-result/v2"
    elif kind == "research_idea_portfolio_reviewer":
        # This role is a real live consumer in PolicyActionDispatcher. Keep its
        # wire contract closed and bind every identity to the exact frozen
        # packet before LiveModelClient prepares (and prices) a request.
        from ..research.idea_portfolio import PortfolioReviewOutput

        candidates = packet.get("candidates")
        if (not isinstance(candidates, list) or not candidates
                or any(not isinstance(item, dict) or not isinstance(item.get("candidate_ref"), str)
                       or not item["candidate_ref"] for item in candidates)):
            raise FrameworkError(
                "output_contract_input_invalid",
                "Idea portfolio review requires candidate aliases from its frozen packet",
            )
        aliases = [item["candidate_ref"] for item in candidates]
        if len(aliases) != len(set(aliases)) or any(len(alias) != 1 or not alias.isupper() for alias in aliases):
            raise FrameworkError("output_contract_input_invalid", "Idea portfolio candidate aliases must be unique capitals")
        schema = PortfolioReviewOutput.model_json_schema()
        schema['required'] = list(dict.fromkeys([*schema.get('required', []), 'pairings']))
        assessment = schema["$defs"]["CandidateAssessment"]
        assessment["properties"]["candidate_ref"] = {"enum": aliases}
        pairing = schema["$defs"]["CandidateRelation"]
        pairing["properties"]["left_ref"] = {"enum": aliases}
        pairing["properties"]["right_ref"] = {"enum": aliases}
        schema["properties"]["candidates"].update(minItems=len(aliases), maxItems=len(aliases))
        expected_pairs = len(aliases) * (len(aliases) - 1) // 2
        schema["properties"]["pairings"].update(minItems=expected_pairs, maxItems=expected_pairs)
        metadata["protocol"] = packet.get("protocol", "idea-portfolio-review/v1")
    elif kind in {"research_reviewer", "research_arbiter"}:
        schema = _review(packet, kind == "research_arbiter")
    elif kind in {"topic_alignment", "experiment_alignment", "claim_alignment"}:
        schema = _alignment(kind, packet)
    elif kind == "p2_experiment_card":
        schema = _card()
    elif kind == "p2_idea_revision":
        from ..policy.author_contract import _flatten_nullable_anyof
        schema = _model("research.models", "P2IdeaDraft")
        for key in ("gap_id", "operator"):
            if key in schema.get("required", ()):
                schema["required"].remove(key)
            if key in packet.get("idea", {}):
                schema["properties"][key] = {"const": packet["idea"][key]}
        schema = _flatten_nullable_anyof(schema)
    elif kind == "implementation_verifier":
        schema = _object({"verdict": {"enum": ["accepted", "rejected", "insufficient"]},
            "reason": {"type": "string", "minLength": 1},
            "findings": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "coverage": _strings(["protocol", "analysis", "isolation"])})
        if packet.get('preparation_requirements'):
            answers = _object({'requirement_id':{'enum':[n['requirement_id'] for n in packet['preparation_requirements']]},
                'verdict':{'enum':['satisfied','unsupported']},'reason':{'type':'string','minLength':3},
                'evidence_refs':_strings(list(packet.get('requirement_evidence', {})))})
            schema['properties']['requirement_results'] = {'type':'array','items':answers,
                'minItems':len(packet['preparation_requirements']),'maxItems':len(packet['preparation_requirements'])}
            schema['required'].append('requirement_results')
    elif kind == "novelty_rejection_sampling":
        schema = _object({
            "substantive_resolution": {"type": "boolean"},
            "is_cosmetic_paraphrase": {"type": "boolean"},
            "reason": {"type": "string", "minLength": 1},
        })
    elif kind == "scout_abstract_relevance":
        score_item = _object({
            "idx": {"type": "integer", "minimum": 0},
            "score": {"type": "integer", "minimum": 0, "maximum": 5},
            "reason": {"type": "string"},
        })
        schema = _object({
            "scores": {"type": "array", "items": score_item},
        })
    else:
        raise FrameworkError("output_contract_missing", f"No explicit output contract is defined for role {kind}")
    metadata.update({key: packet[key] for key in ("packet_id", "stage", "role", "paper_id", "section_id", "section_title")
                     if key in packet})
    correction = ({"mode": "policy_task"} if kind == "policy_selection" else
                  {"mode": "candidate_comparison"} if kind in CANDIDATE_COMPARISON_ROLES else
                  {"mode": "author_draft"} if kind in AUTHOR_DRAFT_ROLES else
                  {"mode": "source_draft"} if kind in SOURCE_DRAFT_ROLES and (kind != "link" or packet.get("protocol") == SOURCE_RELATION_PROTOCOL) else
                  {"mode": "preparation_task"} if kind == 'preparation_step' and packet.get('protocol') == 'experiment-preparation/v1' else None)
    CONCLUSION_NOTE_ALIASES = {"/research_task/reopen_conditions_note": "/research_task/reopen_conditions"}
    references = {}
    if kind in {"research_reviewer", "research_arbiter"}:
        from ..research.references import reference_aliases, REVIEW_REFERENCE_FIELDS
        aliases = reference_aliases(packet["packet"])
        if aliases:
            references = {"reference_aliases": aliases, "reference_fields": REVIEW_REFERENCE_FIELDS}
    plan_packet = kind == 'policy_author_experiment_plan' and packet.get('author_contract_version') in {'experiment-plan-design/v3','experiment-plan-design/v4'}
    return OutputContract(role=kind, schema=schema, semantic_validator=kind + ("/v2" if scoped_startup_audit or kind in {"research_reviewer", "research_candidate_comparator"} or kind == "link" and packet.get("protocol") == SOURCE_RELATION_PROTOCOL else "/v1"), metadata_echoes=metadata,
                          wire_version="selection-catalog/v1" if kind == "policy_selection" and
                          packet.get("packet_version") in {"policy-selection-packet/v2", "policy-selection-packet/v3", "policy-selection-packet/v4", "policy-selection-packet/v5", "policy-selection-packet/v7", "policy-selection-packet/v8"} else 'packet-schema/v1' if plan_packet else "schema-only/v1", **references,
                          **({"list_note_aliases": CONCLUSION_NOTE_ALIASES} if kind == "policy_selection" else {}),
                          **({'representation_rules': ['unknown_top_level_null', 'frozen_constant_fields']}
                             if kind == 'topic_core_exploration' else {}),
                          **({"version": "structured-output/v2", "correction_policy": correction} if correction else {}))


def source_draft_contract(delivered, user):
    """Bind the shared source author policy to an unchanged captured packet.

    A v1 static schema can be strengthened for an unpublished source draft.
    Independent opinions and arbitrary/custom schemas gain no authority here.
    The caller preserves the delivered contract and records the evolution.
    """
    if delivered.role not in SOURCE_DRAFT_ROLES:
        return delivered, None
    current = contract_for_call(delivered.role, user)
    if current.correction_policy is None:
        return delivered, None
    if delivered == current:
        return delivered, None
    # Sections already had a packet-bound schema before source draft authority.
    legacy_schema = current.output_schema if delivered.role == "atom_evidence_sections" else _model(*_MODELS[delivered.role])
    legacy = OutputContract(role=delivered.role, schema=legacy_schema,
        semantic_validator=delivered.role + "/v1", metadata_echoes=current.metadata_echoes,
        wire_version="schema-only/v1")
    if delivered != legacy:
        raise FrameworkError("output_correction_unbound", "Source correction needs its registered delivered schema and exact input")
    from .store import digest
    return current, {"protocol": "source-draft-contract/v1", "role": delivered.role,
        "delivered_sha256": digest(delivered.model_dump(mode="json", by_alias=True)),
        "effective_sha256": digest(current.model_dump(mode="json", by_alias=True))}


def semantic_failure(db, client, error, validator_id):
    """Keep fixture semantics, but durably block an actual live consumer failure."""
    from .operations import OperationService
    from .output import record_semantic_failure
    call_id = getattr(client, "last_call_id", None)
    if call_id and OperationService(db.conn).get(call_id) is not None:
        return record_semantic_failure(db.conn, call_id, error, validator_id)
    return error


def require_live_contract(db, client, condition, message, validator_id):
    """Do not let legacy fixture filtering discard invalid live scientific fields."""
    if not condition:
        error = FrameworkError("invalid_scientific_output", message)
        blocked = semantic_failure(db, client, error, validator_id)
        if blocked is not error:
            raise blocked
