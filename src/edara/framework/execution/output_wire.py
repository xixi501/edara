"""Frozen output instructions and endpoint capability, without network discovery."""
from __future__ import annotations

from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit
from langchain_core.messages import HumanMessage, SystemMessage

from ..domain.contracts import FrameworkError
from .store import canonical

PROCESSING_VERSION = "structured-output-processing/v1"
TEXT_PROCESSING_VERSION = "plain-text-processing/v1"
WIRE_UNSUPPORTED_SCHEMA_KEYWORDS = frozenset({
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "pattern",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "uniqueItems",
    "format",
    "multipleOf",
})
_SCHEMA_MAP_KEYWORDS = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})
_SCHEMA_LIST_KEYWORDS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_SCHEMA_SINGLE_KEYWORDS = frozenset({
    "additionalProperties",
    "unevaluatedProperties",
    "unevaluatedItems",
    "items",
    "contains",
    "propertyNames",
    "not",
    "if",
    "then",
    "else",
})


def sanitize_wire_schema(node: Any) -> Any:
    """Strip strict-incompatible JSON Schema validation keywords at schema positions only.

    Object property names (e.g., ResourceNeed's 'minimum' property), literal
    const/enum/default/examples dicts, and required arrays are preserved intact.
    Local OutputContract / Pydantic validation remains authoritative.
    """
    if isinstance(node, bool) or not isinstance(node, dict):
        return deepcopy(node)
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in WIRE_UNSUPPORTED_SCHEMA_KEYWORDS:
            continue
        if key in _SCHEMA_MAP_KEYWORDS and isinstance(value, dict):
            out[key] = {name: sanitize_wire_schema(subschema) for name, subschema in value.items()}
        elif key in _SCHEMA_LIST_KEYWORDS and isinstance(value, list):
            out[key] = [sanitize_wire_schema(item) for item in value]
        elif key in _SCHEMA_SINGLE_KEYWORDS:
            if isinstance(value, dict):
                out[key] = sanitize_wire_schema(value)
            elif key == "items" and isinstance(value, list):
                out[key] = [sanitize_wire_schema(item) for item in value]
            else:
                out[key] = deepcopy(value)
        else:
            out[key] = deepcopy(value)
    return out


def channel_for(profile):
    explicit = profile.structured_output
    endpoint = profile.base_url.rstrip("/") + "/chat/completions"
    if explicit is not None:
        if (set(explicit) != {"mode", "endpoint", "evidence", "verified"}
                or explicit["mode"] not in {"prompt", "json_object", "json_schema"}
                or explicit["endpoint"] != endpoint or not isinstance(explicit["evidence"], str)
                or not explicit["evidence"] or type(explicit["verified"]) is not bool
                or (explicit["mode"] != "prompt" and not explicit["verified"])):
            raise FrameworkError("output_capability_invalid", "Output capability must explicitly identify this endpoint and its evidence")
        return {"version": "output-channel/v1", **explicit, "basis": "explicit_endpoint"}
    if urlsplit(profile.base_url).hostname == "api.deepseek.com":
        return {"version": "output-channel/v1", "mode": "json_object", "endpoint": endpoint,
                "evidence": "https://api-docs.deepseek.com/api/create-chat-completion/",
                "verified": False, "basis": "official_documentation_not_live_probed"}
    return {"version": "output-channel/v1", "mode": "prompt", "endpoint": endpoint,
            "evidence": "Endpoint structured-output support is undeclared", "verified": False,
            "basis": "unknown"}


def wire_schema(contract):
    """Metadata is an optional exact echo, unless it is a scientific field."""
    from copy import deepcopy
    from .output_contract import scientific_field_declared
    schema = deepcopy(contract["schema"])
    if 'frozen_constant_fields' in contract.get('representation_rules', []):
        fixed = {key for key, field in schema.get('properties', {}).items() if isinstance(field, dict) and 'const' in field}
        schema['required'] = [key for key in schema.get('required', []) if key not in fixed]
    echoes = {key: {"const": value} for key, value in contract.get("metadata_echoes", {}).items()
              if not scientific_field_declared(contract, key)}
    visited = set()

    def extend(node):
        if not isinstance(node, dict) or id(node) in visited:
            return
        visited.add(id(node))
        types = node.get("type", ())
        if (types == "object" or "object" in types or "properties" in node
                or node.get("additionalProperties") is False or node.get("unevaluatedProperties") is False):
            node.setdefault("properties", {}).update(deepcopy(echoes))
        if "$ref" in node:
            target = schema
            for part in node["$ref"][2:].split("/") if node["$ref"] != "#" else ():
                key = part.replace("~1", "/").replace("~0", "~")
                target = target[int(key)] if isinstance(target, list) else target[key]
            extend(target)
        for keyword in ("allOf", "anyOf", "oneOf"):
            for child in node.get(keyword, ()):
                extend(child)

    if echoes:
        extend(schema)
    aliases = {reference: alias for alias, reference in contract.get("reference_aliases", {}).items()}

    def short_enums(node):
        if isinstance(node, dict):
            for key, child in node.items():
                if key == "enum" and isinstance(child, list):
                    node[key] = [aliases.get(value, value) if isinstance(value, str) else value for value in child]
                else:
                    short_enums(child)
        elif isinstance(node, list):
            for child in node:
                short_enums(child)

    if aliases:
        short_enums(schema)
    return sanitize_wire_schema(schema)


def wire_messages(request):
    system = request["system"]
    if request.get('response_mode') == 'text/v1' and system == '':
        return [HumanMessage(content=request['user'])]
    if request.get("output_contract"):
        if request['output_contract'].get('wire_version') == 'packet-schema/v1':
            import json
            from .output_contract import strict_equal
            try:
                packet = json.loads(request['user'])
            except (TypeError, ValueError) as error:
                raise FrameworkError('output_contract_invalid','The frozen packet schema is missing') from error
            if not strict_equal(packet.get('output_schema'), request['output_contract']['schema']):
                raise FrameworkError('output_contract_invalid','Packet schema differs from the frozen output contract')
            system += ('\nReturn exactly one JSON object matching output_schema in the supplied packet. '
                       'That is the complete scientific output schema; do not repeat packet metadata. '
                       'Use only supplied references and do not invent missing scientific content.')
            return [SystemMessage(content=system), HumanMessage(content=request['user'])]
        if (request["output_contract"].get("wire_version") == "selection-catalog/v1"
                and request["output_contract"].get("role") == "policy_selection"):
            system += ('\nReturn exactly one JSON object with offer_id, reason, research_task. '
                       'Choose an enabled offer actually shown in this packet and use its task_schema_ref '
                       'in the supplied task_schemas. The reference directory is scoped to this request. '
                       'Do not invent missing scientific content or machine authority.')
            return [SystemMessage(content=system), HumanMessage(content=request["user"])]
        if request["output_contract"].get("wire_version") in {"schema-only/v1", "selection-catalog/v1"}:
            # Internal channels, execution identities and processing versions do
            # not belong to the model's scientific output interface.
            system += "\nReturn exactly one JSON object matching this output schema. Do not invent missing scientific content. "
            system += "Use the supplied packet's reference keys only in the declared reference fields.\n"
            system += canonical(wire_schema(request["output_contract"]))
            return [SystemMessage(content=system), HumanMessage(content=request["user"])]
        binding = {key: value for key, value in request["output_contract"].items() if key != "schema"}
        if request["output_channel"]["mode"] != "json_schema":
            binding["schema"] = wire_schema(request["output_contract"])
        system += "\nOutput contract (JSON; local validation remains authoritative):\n" + canonical({
            "contract": binding,
            "channel": request["output_channel"],
            "rules": "Return exactly one JSON object. Do not invent missing scientific content. Optional program metadata echoes must match exactly."})
    return [SystemMessage(content=system), HumanMessage(content=request["user"])]


def wire_parameters(request):
    if not request.get("output_contract"):
        return None
    mode = request["output_channel"]["mode"]
    if mode == "json_object":
        return {"response_format": {"type": "json_object"}}
    if mode == "json_schema":
        return {"response_format": {"type": "json_schema", "json_schema": {
            "name": "research_output", "strict": True, "schema": wire_schema(request["output_contract"])}}}
    return {}


def verify_output_wire(profile, prepared, request):
    if request.get('response_mode') == 'text/v1':
        if (request.get('output_contract') is not None or request.get('output_channel') is not None
                or request.get('processing_version') != TEXT_PROCESSING_VERSION
                or prepared.body.get('response_format') is not None):
            raise FrameworkError('output_contract_invalid', 'Plain text must preserve the original prompts without a JSON channel')
        return
    if request.get('response_mode') not in {None, 'json'}:
        raise FrameworkError('output_contract_invalid', 'Unknown response mode')
    if not request.get("output_contract"):
        return
    from .output_contract import OutputContract
    contract = OutputContract.model_validate(request["output_contract"])
    if contract.model_dump(mode="json", by_alias=True) != request["output_contract"]:
        raise FrameworkError("output_contract_invalid", "Stored output contract differs from its canonical form")
    if (request.get("output_channel") != channel_for(profile)
            or request.get("processing_version") != PROCESSING_VERSION):
        raise FrameworkError("output_contract_invalid", "Frozen output channel or processor differs")
    expected = wire_parameters(request).get("response_format")
    if prepared.body.get("response_format") != expected:
        raise FrameworkError("output_contract_invalid", "Actual response_format differs from the frozen channel")
