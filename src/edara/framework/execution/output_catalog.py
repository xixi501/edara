"""Output contracts for the existing consumers, bound to their actual input packet.

These schemas validate representation. Scientific acceptance and reference checks
remain with the original stage consumer; a valid rejection is a valid response.
"""
from __future__ import annotations

import json
from copy import deepcopy
from importlib import import_module

from ..domain.contracts import FrameworkError
from .output_contract import AUTHOR_DRAFT_ROLES, SOURCE_DRAFT_ROLES, OutputContract

SOURCE_RELATION_PROTOCOL = "source-relation-draft/v2"


_MODELS = {
    "atomize": ("p1a.models", "AtomizerOutput"),
    "link": ("p1a.models", "LinkerOutput"),
    "find_gaps": ("p1b.models", "GapOutput"),
    "ideate": ("p1b.models", "IdeatorOutput"),
    "critic": ("p1b.models", "CriticOutput"),
    "edge_critic": ("p1b.models", "EdgeCriticOutput"),
    "edge_critic_batch": ("p1b.models", "EdgeCriticOutput"),
    "canonicalize": ("p2.models", "CanonicalOutput"),
    "cross_edges": ("p2.models", "CrossOutput"),
    "atom_evidence_relations": ("p2.models", "AtomEvidenceRelationOutput"),
    "atom_evidence_sections": ("p1a.agents", "TargetSectionSelection"),
    "atom_evidence_screen": ("policy.atom_evidence", "CandidateScreen"),
    "p2_gaps": ("p2.models", "P2GapOutput"),
    "p2_ideas": ("p2.models", "P2IdeaOutput"),
    "p2_critic": ("p1b.models", "CriticOutput"),
    "p2_method": ("p2.models", "MethodOutput"),
    "p2_method_critic": ("p2.models", "MethodCriticOutput"),
    "p3_editor": ("p3.models", "ProposalDraft"),
    "p3_final_review": ("p3.models", "FinalReview"),
    "topic_plan": ("topic.models", "TopicBrief"),
    "topic_plan_v2": ("topic.models", "StartupBriefV2"),
    "startup_audit": ("policy.bootstrap", "StartupAudit"),
    "coverage": ("topic.models", "CoverageAssessment"),
    "policy_decision": ("policy.intent", "ActionIntent"),
    "policy_evidence_assessment": ("policy.actions", "EvidenceAssessmentWire"),
    "implementation": ("experiments.models", "ImplementationBundle"),
    "preparation_step": ("experiments.preparation", "PreparationStep"),
    "reference_analyst": ("experiments.models", "ReferenceImplementation"),
    "p4a_judge": ("p4a.models", "JudgeOutput"),
    "p4b_generate": ("p3.models", "ProposalDraft"),
    "p4b_judge": ("p4b.models", "PairJudgment"),
}
_AUTHORS = {
    "idea": ("p2.models", "P2IdeaDraft"), "method": ("p2.models", "MethodDraft"),
    "proposal": ("p3.models", "ProposalDraft"),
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
    # uniqueItems only compares whole objects, so different reasons could still
    # duplicate one identity. Exact count plus each identity's presence cannot.
    schema["properties"]["assessments"].update(minItems=len(identities), maxItems=len(identities), allOf=[
        {"contains": {"type": "object", "properties": {field: {"const": identity}},
                      "required": [field], "additionalProperties": True}} for identity in identities])
    schema["required"] = ["assessments"]


def _union(branches):
    """Hoist local definitions so branch-local Pydantic references remain valid."""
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
    return {"oneOf": result, **({"$defs": definitions} if definitions else {})}


def _selection(packet):
    from ..policy.selection_packet import task_schema
    from ..policy.offers import OfferSelection
    reason_schema = {k: v for k, v in OfferSelection.model_json_schema()["properties"]["reason"].items()
                     if k != "title"}
    branches, groups = [], {}
    for offer in packet.get("offers", []):
        if offer.get("enabled") is not True:
            continue
        identity = json.dumps(task_schema(packet, offer), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        groups.setdefault(identity, []).append(offer["offer_id"])
    for encoded, offer_ids in groups.items():
        task = json.loads(encoded)
        definitions = task.pop("$defs", {})
        branch = _object({"offer_id": {"enum": offer_ids},
                          "reason": reason_schema, "research_task": task})
        if definitions:
            branch["$defs"] = definitions
        branches.append(branch)
    if not branches:
        raise FrameworkError("output_contract_missing", "No enabled offer has a scientific task schema")
    return _union(branches)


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
            item["allOf"] = [{"if": {"properties": {"decision": {"const": "dismissed"}}},
                              "then": {"properties": {"evidence_refs": {"minItems": 1}}}}]
        else:
            item = _object({"verdict": {"enum": ["pass", "partial", "insufficient", "misaligned"]},
                            "reason": {"type": "string", "minLength": 1},
                            "evidence_ids": _strings(evidence), "required_changes": _strings()})
            passed = {"required_changes": {"maxItems": 0}}
            from ..research.rubrics import staged
            if criterion == "grounding" or staged(material) and criterion == 'rubric:dat-01':
                passed["evidence_ids"] = {"minItems": 1}
            from ..policy.candidate_evidence import check_for
            source_check = check_for(material, criterion)
            if source_check:
                item['properties']['evidence_ids'] = _strings(source_check['allowed_evidence_ids'])
                passed['evidence_ids'] = {'minItems': 1}
            if field_references:
                from ..research.references import finding_reference_domains
                allowed, required = finding_reference_domains(material, criterion,
                    evidence_ids=evidence_set, packet_refs=refs)
                item['properties']['evidence_ids'] = _strings(sorted(allowed))
                if required is not None:
                    passed['evidence_ids'] = {'minItems': 1,
                        'contains': {'enum': sorted(required)} if required else False}
            if criterion.startswith("review_output:"):
                item["properties"]["review_refs"] = _strings([key for key in material["required_criteria"] if not key.startswith("review_output:")])
                item["properties"]["artifact_refs"] = _strings(sorted(ref for ref in refs if ref.startswith("packet:/target/payload/")))
                item["required"].extend(["review_refs", "artifact_refs"])
                passed.update(review_refs={"minItems": 1}, artifact_refs={"minItems": 1})
            if (material.get('change_context') or {}).get('protocol') == 'review-field-changes/v1':
                item['properties']['artifact_refs'] = _strings(sorted(ref for ref in refs if ref.startswith('packet:/target/payload/')))
                if 'artifact_refs' not in item['required']:item['required'].append('artifact_refs')
            from ..research.rubrics import check_for as rubric_for, properties as rubric_properties, supports_future
            if rubric_for(material, criterion):
                item['properties']['rubric'] = rubric_properties(material, criterion=criterion)
                item['properties']['artifact_refs'] = _strings(sorted(ref for ref in refs
                    if ref.startswith(('packet:/target/payload/', 'packet:/upstream/'))), minimum=1)
                item['required'] = list(dict.fromkeys([*item['required'], 'rubric', 'artifact_refs']))
            item["allOf"] = [{"if": {"properties": {"verdict": {"const": "pass"}}},
                              "then": {"properties": passed}}]
            if rubric_for(material, criterion) and staged(material):
                current_transition = TRANSITIONS[material['target']['kind']]
                rubric_props = item['properties']['rubric']['properties']
                if not supports_future(material, criterion):
                    item['allOf'].append({
                        'if': {'properties': {'verdict': {'const': 'pass'}}},
                        'then': {'properties': {'rubric': {'properties': {
                            **rubric_props,
                            'level': {'enum': ['stage_adequate', 'well_supported']},
                            'required_by': {'type': 'null'}, 'verification_stage': {'type': 'null'}}}}},
                        'else': {'properties': {'required_changes': {'minItems': 1}, 'rubric': {'properties': {
                            **rubric_props,
                            'level': {'enum': ['not_met', 'major_gap']},
                            'required_by': {'const': current_transition},
                            'verification_stage': {'const': 'design'}}}}}})
                else:
                    transitions = list(TRANSITIONS.values())
                    later = transitions[transitions.index(current_transition) + 1:]
                    plan_stage = material['target']['kind'] == 'experiment_plan'
                    future_due = [current_transition, *later] if plan_stage else later
                    item['allOf'].extend([
                        {'if': {'properties': {'verdict': {'const': 'pass'}}},
                         'then': {'properties': {'rubric': {'properties': {
                             **rubric_props,
                             'applicability': {'const': 'current'},
                             'level': {'enum': ['stage_adequate', 'well_supported']},
                             'required_by': {'type': 'null'}, 'verification_stage': {'type': 'null'}}}}},
                         'else': {'properties': {'required_changes': {'minItems': 1}}}},
                        {'if': {'properties': {'verdict': {'const': 'misaligned'}}},
                         'then': {'properties': {'rubric': {'properties': {
                             **rubric_props,
                             'applicability': {'const': 'current'}}}}}},
                        {'if': {'properties': {'verdict': {'enum': ['partial', 'insufficient', 'misaligned']},
                                               'rubric': {'properties': {'applicability': {'const': 'current'}}}}},
                         'then': {'properties': {'rubric': {'properties': {
                             **rubric_props,
                             'level': {'enum': ['not_met', 'major_gap']},
                             'required_by': {'const': current_transition},
                             'verification_stage': {'const': 'design'}}}}}},
                        {'if': {'properties': {'rubric': {'properties': {'applicability': {'const': 'future'}}}}},
                         'then': {'properties': {'rubric': {'properties': {
                             **rubric_props,
                             'level': {'const': 'pending'},
                             'required_by': {'enum': future_due} if future_due else False,
                             'verification_stage': {'enum': ['design', 'preparation', 'execution']}}}}}},
                    ])
                    if plan_stage:
                        item['allOf'].append({
                            'if': {'properties': {'rubric': {'properties': {
                                'applicability': {'const': 'future'},
                                'required_by': {'const': current_transition}}}}},
                            'then': {'properties': {'rubric': {'properties': {
                                **rubric_props,
                                'verification_stage': {'enum': ['preparation', 'execution']}}}}}})
            if material.get('change_context'):
                item['allOf'].append({'if':{'properties':{'verdict':{'enum':['partial','insufficient','misaligned']}}},
                                      'then':{'properties':{'artifact_refs':{'minItems':1}}}})
            from ..research.design_oversight import NOVELTY_CRITERION, novelty_sources
            if criterion == NOVELTY_CRITERION:
                work = sorted(novelty_sources(material))
                item['allOf'].append({'if': {'properties': {'verdict': {'enum': ['pass', 'misaligned']}}},
                                      'then': {'properties': {'evidence_ids': {
                                          'contains': {'enum': work} if work else False}}}})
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
            limit['properties']['verification_stage'] = {'enum':['design','preparation','execution']}
            limit['required'].append('verification_stage')
            ready = ['plan_to_execution'] if material['target']['kind'] == 'experiment_plan' else []
            limit['properties']['required_by'] = {'enum':list(dict.fromkeys([*ready, *future]))} if ready or future else False
            limit['allOf'] = [{'if':{'properties':{'verification_stage':{'const':'design'}},
                                      'required':['verification_stage']},
                              'then':{'properties':{'required_by':{'enum':future} if future else False}}}]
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


def _card():
    canonical = _model("p2.models", "ExperimentCard")
    text = {"type": "string", "minLength": 1}
    flat = _object({key: deepcopy(text) for key in (
        "hypothesis", "manipulation", "primary_rq_id", "baseline", "primary_outcome",
        "analysis_unit", "resource_envelope")})
    flat["properties"].update(factor_names=_strings(minimum=1),
        factor_levels={"type": "object", "additionalProperties": _strings(minimum=2)},
        condition_labels=_strings(minimum=1), condition_levels={"type": "array", "minItems": 1,
            "items": {"type": "object", "additionalProperties": text}},
        data=_strings(minimum=1), repetitions={"type": "integer", "minimum": 2, "maximum": 100})
    flat["required"] = list(flat["properties"])
    return _union([canonical, flat])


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
    compute = [n['node_id'] for n in packet['plan'].get('protocol', []) if n.get('kind') == 'compute']
    reference = {'type': 'string', 'minLength': 1}
    parameters = {name: embed(value, name) for name, value in tools.items()}
    parameters.update({
        'submit_implementation': _object({}), 'needs_resources': _object({}), 'needs_design': _object({}),
        'verify_implementation': _object({'implementation_id': reference}),
        'finish': _object({'implementation_id': reference}),
        'run_preflight': _object({'implementation_id': reference,
            'node_id': {'enum': compute} if compute else False,
            'input': {'type': 'object', 'additionalProperties': True}}, ['implementation_id', 'node_id']),
        'read_preparation_result': _object({'step_id': reference, 'offset': {'type': 'integer', 'minimum': 0},
            'max_chars': {'type': 'integer', 'minimum': 1, 'maximum': 64000}}, ['step_id'])})
    schema['allOf'] = []
    for action in actions:
        fields = {'parameters': parameters[action],
            'implementation': {'$ref': '#/$defs/'+implementation_type} if action == 'submit_implementation' else {'type': 'null'},
            'requirements': {'type': 'array', 'items': needs, 'minItems': 1} if action == 'needs_resources' and not system_owned else {'type': 'array', 'maxItems': 0}}
        required = ['implementation'] if action == 'submit_implementation' else ['external_requests' if system_owned else 'requirements'] if action == 'needs_resources' else []
        if system_owned:
            fields['external_requests'] = {'type':'array', 'items':{'$ref':'#/$defs/ExternalRequest'}, 'minItems':1} if action == 'needs_resources' else {'type':'array','maxItems':0}
            fields['design_task'] = {'$ref':'#/$defs/'+('DesignChangeTask' if task_runtime else 'DesignTask')} if action == 'needs_design' else {'type':'null'}
            if action == 'needs_design': required.append('design_task')
        if parameters[action].get('required'):
            required.append('parameters')
        schema['allOf'].append({'if': {'properties': {'action': {'const': action}}, 'required': ['action']},
            'then': {'properties': fields, 'required': required}})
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
        from ..policy.topic_core_contracts import output_schema
        schema = output_schema(core_roles[kind], packet)
        if kind == 'topic_core_exploration':
            schema['properties']['atom_id']['const'] = packet['review_packet']['artifact']['target']['atom_id']
    elif kind in _MODELS:
        schema = _model(*_MODELS[kind])
        if scoped_startup_audit:
            schema = _model('policy.bootstrap', 'StartupScopeAudit')
        if kind == "edge_critic_batch":
            from ..p1b.cross_review import batch_schema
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
        if kind == "atom_evidence_sections":
            schema["properties"]["section_ids"].update(maxItems=packet["max_sections"], uniqueItems=True)
            schema["properties"]["section_ids"]["items"] = {"enum": [item["section_id"] for item in packet["sections"]]}
        if kind in {"atom_evidence_screen", "atom_evidence_relations"}:
            field = "hit_id" if kind == "atom_evidence_screen" else "evidence_id"
            candidates = packet.get("candidates")
            if (not isinstance(candidates, list) or not candidates or
                    any(not isinstance(item, dict) or not isinstance(item.get(field), str)
                        or not item[field] for item in candidates)):
                raise FrameworkError("source_relation_input_invalid", "Source drafts need explicit candidate identities")
            ids = [item[field] for item in candidates]
            if len(ids) != len(set(ids)) or (kind == "atom_evidence_relations"
                    and packet.get("target_atom", {}).get("evidence_id") in ids):
                raise FrameworkError("source_relation_input_invalid", "Source candidates must be distinct and exclude any target")
            _exact_assessments(schema, "CandidateAssessment" if kind == "atom_evidence_screen" else "AtomEvidenceRelation", field, ids)
        if kind == 'preparation_step' and packet.get('protocol') == 'experiment-preparation/v1':
            schema = preparation_output_schema(packet)
            metadata.update(protocol=packet['protocol'], plan_version_id=packet['plan_version_id'])
        if kind == "policy_evidence_assessment":
            item = schema["$defs"]["EvidenceAssessmentWireItem"]["properties"]
            item["verdict"] = {"enum": ["supports", "contradicts", "mixed", "insufficient"]}
            if packet:
                problem_count = len(
                    packet.get("problems")
                    or (packet.get("task") or {}).get("problem_ids")
                    or []
                )
                problem_refs = [f"p{index}" for index in range(1, problem_count + 1)]
                evidence_refs = [f"e{index}" for index, _ in enumerate(packet.get("evidence") or [], 1)]
                item["problem_ref"] = {"enum": problem_refs}
                item["evidence_refs"] = _strings(evidence_refs)
                _exact_assessments(schema, 'EvidenceAssessmentWireItem', 'problem_ref', problem_refs)
                schema['$defs']['EvidenceAssessmentWireItem']['allOf'] = [{
                    'if': {'properties': {'verdict': {'enum': ['supports', 'contradicts', 'mixed']}}, 'required': ['verdict']},
                    'then': {'properties': {'evidence_refs': {'minItems': 1}}}}]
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
                for name in ('RequirementInterpretation', 'RequirementInterpretationPart'):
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
        schema["properties"]["candidates"].update(minItems=len(aliases), maxItems=len(aliases), allOf=[
            {"contains": {"additionalProperties": True, "properties": {"candidate_ref": {"const": alias}},
                          "required": ["candidate_ref"]}} for alias in aliases])
        expected_pairs = len(aliases) * (len(aliases) - 1) // 2
        schema["properties"]["pairings"].update(minItems=expected_pairs, maxItems=expected_pairs, allOf=[
            {"contains": {"additionalProperties": True,
                          "properties": {"left_ref": {"const": left}, "right_ref": {"const": right}},
                          "required": ["left_ref", "right_ref"]}}
            for index, left in enumerate(sorted(aliases)) for right in sorted(aliases)[index + 1:]])
        if not expected_pairs:
            schema['properties']['pairings'].pop('allOf')
        metadata["protocol"] = packet.get("protocol", "idea-portfolio-review/v1")
    elif kind in {"research_reviewer", "research_arbiter"}:
        schema = _review(packet, kind == "research_arbiter")
    elif kind in {"topic_alignment", "experiment_alignment", "claim_alignment"}:
        schema = _alignment(kind, packet)
    elif kind == "p2_experiment_card":
        schema = _card()
    elif kind == "p2_idea_revision":
        schema = _model("p2.models", "P2IdeaDraft")
        for key in ("gap_id", "operator"):
            schema["required"].remove(key)
            if key in packet.get("idea", {}):
                schema["properties"][key] = {"const": packet["idea"][key]}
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
    else:
        raise FrameworkError("output_contract_missing", f"No explicit output contract is defined for role {kind}")
    metadata.update({key: packet[key] for key in ("packet_id", "stage", "role", "paper_id", "section_id", "section_title")
                     if key in packet})
    correction = ({"mode": "policy_task"} if kind == "policy_selection" else
                  {"mode": "candidate_comparison"} if kind == "research_candidate_comparator" else
                  {"mode": "author_draft"} if kind in AUTHOR_DRAFT_ROLES else
                  {"mode": "source_draft"} if kind in SOURCE_DRAFT_ROLES and (kind != "link" or packet.get("protocol") == SOURCE_RELATION_PROTOCOL) else
                  {"mode": "preparation_task"} if kind == 'preparation_step' and packet.get('protocol') == 'experiment-preparation/v1' else None)
    from ..policy.action_contract import CONCLUSION_NOTE_ALIASES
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
