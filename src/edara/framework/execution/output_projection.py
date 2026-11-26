"""Verified local interpretation of old envelope echoes and incomplete paths."""
from __future__ import annotations

import json
import re
from copy import deepcopy

from ..domain.contracts import FrameworkError
from .output_contract import OutputContract, OutputIssue, decode_output, scientific_field_declared, strict_equal, _declared
from .store import digest

PROJECTION_VERSION = "output-local-projection/v1"
EVIDENCE_ALIAS_VERSION = "output-review-evidence-alias/v1"
FIELD_ALIAS_VERSION = "output-review-field-alias/v1"
ATOMIZER_LIMITATION_VERSION = "output-atomizer-limitations/v1"
REVIEW_PACKET_ECHO_VERSION = "output-review-packet-echo/v1"
UNCONSUMED_VERSION = "output-undeclared-fields/v1"
EMPTY_COLLECTION_VERSION = "output-empty-collections/v1"
REVIEW_REFERENCE_VERSION = "output-review-reference-types/v1"
PLAN_ROUTING_REFERENCE_VERSION = "output-plan-routing-references/v1"
REVIEW_CHECK_ID_VERSION = "output-review-check-identity/v1"
SOURCE_SECTION_ID_VERSION = "output-source-section-identity/v1"


def _source_section_identities(candidate, contract, request):
    """Remove stray ASCII whitespace only inside one uniquely frozen section ID.

    The complete directory and original schema must agree. No case folding,
    character insertion, fuzzy matching, reordering or rationale edits occur.
    """
    if contract.role != 'atom_evidence_sections' or not isinstance(candidate.get('section_ids'), list):
        return []
    try:
        if OutputContract.model_validate(request.get('output_contract')) != contract:
            return []
        packet = json.loads(request['user'])
        identities = [item['section_id'] for item in packet['sections']]
        schema = contract.output_schema['properties']['section_ids']
        if (not identities or any(not isinstance(value, str) or not value for value in identities)
                or len(set(identities)) != len(identities)
                or schema['items'].get('enum') != identities
                or schema.get('maxItems') != packet['max_sections'] or schema.get('uniqueItems') is not True):
            return []
    except (FrameworkError, ValueError, TypeError, KeyError, AttributeError):
        return []
    compact = lambda value: re.sub(r'[ \t\r\n\f\v]', '', value)
    changes = []
    for index, value in enumerate(candidate['section_ids']):
        if not isinstance(value, str) or value in identities:
            continue
        normalized = compact(value)
        if normalized == value:
            continue
        matches = [identity for identity in identities if compact(identity) == normalized]
        if len(matches) != 1 or matches[0] != normalized:
            continue
        candidate['section_ids'][index] = matches[0]
        changes.append({'rule': 'unique_frozen_section_identity', 'path': ['section_ids', index],
            'before': value, 'after': matches[0], 'directory_sha256': digest(identities)})
    return changes


def _review_check_identities(candidate, contract, request, packet):
    """Restore a single omitted ID character only from a redundant exact citation.

    No title/prose matching, target selection or finding replacement is allowed.
    Every dimension of the same damaged identity must bind the same source.
    """
    if contract.role != 'research_reviewer' or not isinstance(candidate.get('items'), dict):
        return []
    try:
        if OutputContract.model_validate(request.get('output_contract')) != contract:
            return []
        from ..research.references import normalize_review_output
        normalized = normalize_review_output(candidate, packet)
    except (FrameworkError, ValueError, TypeError):
        return []
    checks = packet.get('candidate_evidence', {}).get('checklist', [])
    known = {c['atom_id'] for c in checks if c.get('atom_id')}
    replacements, sources = {}, {}
    for key, item in normalized['items'].items():
        if key in packet['required_criteria'] or not key.startswith('source:') or not isinstance(item, dict):
            continue
        identity, separator, dimension = key[len('source:'):].rpartition(':')
        refs = item.get('evidence_ids')
        if not separator or identity in known or not isinstance(refs, list) or any(not isinstance(r, str) for r in refs):
            continue
        matches = [c for c in checks if c.get('dimension') == dimension and c.get('atom_id') in refs
            and c['criterion'] in packet['required_criteria']
            and c['criterion'] == 'source:' + c['atom_id'] + ':' + dimension
            and len(c['atom_id']) == len(identity) + 1
            and any(c['atom_id'][:i] + c['atom_id'][i+1:] == identity for i in range(len(c['atom_id'])))
            and set(refs) <= set(c['allowed_evidence_ids'])]
        if len(matches) != 1:
            continue
        match = matches[0]
        if (match['criterion'] in candidate['items'] or match['criterion'] in replacements.values()
                or identity in sources and sources[identity] != match['atom_id']):
            return []
        replacements[key] = match['criterion']
        sources[identity] = match['atom_id']
    if not replacements:
        return []
    candidate['items'] = {replacements.get(key, key): value for key, value in candidate['items'].items()}
    return [{'rule': 'redundant_source_check_identity', 'path': ['items'], 'before': key,
             'after': value, 'identity_basis': 'original_checklist_dimension_and_exact_item_citation'}
            for key, value in replacements.items()]


def _review_reference_contract(contract, request):
    """Interpret an exact old Reviewer schema against its own packet domains.

    This changes only reference typing. The saved schema, wire, scientific
    judgments and source-evidence duties remain independently verifiable.
    """
    if contract.role != 'research_reviewer' or contract.semantic_validator != 'research_reviewer/v1':
        return None
    try:
        if OutputContract.model_validate(request.get('output_contract')) != contract:
            return None
        from .output_catalog import _review
        from ..research.references import reference_aliases, REVIEW_REFERENCE_FIELDS
        delivered = json.loads(request['user'])
        aliases = reference_aliases(delivered['packet'])
        if (dict(contract.reference_aliases) != aliases or
                tuple(contract.reference_fields) != (REVIEW_REFERENCE_FIELDS if aliases else ()) or
                contract.output_schema != _review(delivered, False, field_references=False)):
            return None
        return contract.model_copy(update={'output_schema': _review(delivered, False),
                                          'semantic_validator': 'research_reviewer/v2'})
    except (FrameworkError, ValueError, TypeError, KeyError):
        return None


def _exact_members(value, expected):
    # An echo may omit machine members, but may not introduce or alter one.
    if strict_equal(value, expected):
        return True
    if isinstance(value, dict) and isinstance(expected, dict):
        return bool(value) and set(value) <= set(expected) and all(
            strict_equal(child, expected[key]) for key, child in value.items())
    return strict_equal(value, expected)


def _short_evidence_aliases(packet, contract, frozen, *, field_aliases=True):
    """Resolve unique evidence/field shorthand from the exact frozen directory."""
    if not frozen or not contract.reference_aliases:
        return {}
    from ..research.references import reference_aliases
    try:
        if OutputContract.model_validate(frozen) != contract:
            return {}
        aliases = reference_aliases(packet)
    except (FrameworkError, ValueError, TypeError):
        return {}
    if aliases != dict(contract.reference_aliases):
        return {}
    grouped = {}
    for alias, reference in aliases.items():
        if re.fullmatch((r"[ef]" if field_aliases else r"e") + r"[1-9][0-9]*-[0-9a-f]{10}", alias):
            grouped.setdefault(alias.split("-")[0], []).append((alias, reference))
    # A canonical reference remains itself, even if its spelling looks like shorthand.
    canonical = set(aliases.values())
    return {short: matches[0] for short, matches in grouped.items()
            if len(matches) == 1 and short not in canonical}


def _atomizer_limitation_aliases(candidate, contract, frozen):
    """Preserve a singular source limitation only in its declared absent list field."""
    if contract.role != "atomize" or not frozen:
        return []
    try:
        if OutputContract.model_validate(frozen) != contract:
            return []
    except (FrameworkError, ValueError, TypeError):
        return []
    from .output_diagnostics import _resolved
    root = contract.output_schema
    changes = []
    for group in ("atoms", "statements"):
        collection = _resolved(root.get("properties", {}).get(group, {}), root)
        if not isinstance(collection, dict) or collection.get("type") != "array":
            continue
        item_schema = _resolved(collection.get("items", {}), root)
        if not isinstance(item_schema, dict) or _declared("limitation", item_schema, root):
            continue
        target = _resolved(item_schema.get("properties", {}).get("limitations", {}), root)
        if not isinstance(target, dict) or target.get("type") != "array":
            continue
        element = _resolved(target.get("items", {}), root)
        if not isinstance(element, dict) or element.get("type") != "string":
            continue
        items = candidate.get(group)
        if not isinstance(items, list):
            continue
        for index, item in enumerate(items):
            if not isinstance(item, dict) or "limitation" not in item or "limitations" in item:
                continue
            value = item["limitation"]
            if not isinstance(value, str) or not value.strip():
                continue
            item["limitations"] = [value]
            del item["limitation"]
            changes.append({"rule": "declared_atomizer_limitation",
                "source_path": [group, index, "limitation"],
                "target_path": [group, index, "limitations"], "value": value})
    return changes


def _review_packet_echo(candidate, contract, request):
    """Keep an exact nested system packet echo outside the scientific body."""
    if scientific_field_declared(contract, 'packet_id') or 'packet_id' not in candidate:
        return None
    try:
        if OutputContract.model_validate(request.get('output_contract')) != contract:
            return None
        packet = json.loads(request['user'])
        if not isinstance(packet, dict):
            return None
        from ..domain.review_packet import ReviewPacket
        body = {k: v for k, v in packet.items() if k not in {"packet_id", "packet_sha256"}}
        sha = digest(body)
        if (packet.get("protocol") != "topic-core-contracts/v1" or packet.get("packet_sha256") != sha
                or packet.get("packet_id") != "topic-core-packet-" + sha[:24]):
            raise FrameworkError("topic_core_contract_invalid", "Packet identity differs from its frozen scope")
        identity = {key: packet[key] for key in ("packet_id", "packet_sha256", "round_id",
                                                "core_set_id", "core_set_sha256", "target_sha256")}
        review = ReviewPacket.model_validate(packet['review_packet'])
    except (FrameworkError, ValueError, TypeError, KeyError):
        return None
    if (contract.role != 'topic_' + review.target_kind
            or packet['kind'] != review.target_kind
            or contract.metadata_echoes.get('packet_id') != identity['packet_id']
            or candidate['packet_id'] != review.packet_id
            or review.packet_id == identity['packet_id']):
        return None
    return {'rule': 'verified_nested_review_packet_echo', 'path': ['packet_id'],
            'source_path': ['review_packet', 'packet_id'], 'value': candidate.pop('packet_id'),
            'outer_packet_id': identity['packet_id'], 'packet_sha256': identity['packet_sha256']}


def projection_candidate(raw, contract, request, *, field_aliases=True, routing_aliases=True):
    """Retain proved representation changes even when other fields remain invalid.

    This is an intermediate value, never a validated output or permission to
    publish. Consumers must still apply the frozen schema and scientific gate.
    """
    from .output_wire import wire_schema
    candidate, changes, metadata = deepcopy(raw), [], {}
    short_alias_changes = []
    check_id_changes = []
    routing_alias_changes = []
    if not isinstance(candidate, dict) or not isinstance(request, dict):
        return None
    frozen = request.get("output_contract")
    section_id_changes = _source_section_identities(candidate, contract, request)
    changes.extend(section_id_changes)
    packet_echo = _review_packet_echo(candidate, contract, request)
    if packet_echo:
        changes.append(packet_echo)
        metadata['packet_id'] = packet_echo['value']
    limitation_changes = _atomizer_limitation_aliases(candidate, contract, frozen)
    changes.extend(limitation_changes)
    if frozen and not frozen.get("wire_version"):
        envelope = {key: value for key, value in frozen.items() if key != "schema"}
        if request.get("output_channel", {}).get("mode") != "json_schema":
            envelope["schema"] = wire_schema(frozen)
        for key, expected in (("contract", envelope), ("channel", request.get("output_channel"))):
            if key not in candidate or scientific_field_declared(contract, key):
                continue
            if not _exact_members(candidate[key], expected):
                return None
            value = candidate.pop(key)
            metadata[key] = value
            changes.append({"rule": "verified_wire_echo", "path": [key], "value": value,
                            "expected_hash": digest(expected)})
    if contract.role in {"research_reviewer", "research_arbiter"}:
        try:
            packet = json.loads(request["user"])["packet"]
        except (ValueError, KeyError, TypeError):
            return None
        from ..research.references import review_catalog, project_references, REVIEW_REFERENCE_FIELDS
        from ..research.reviews import _valid_ref
        if not isinstance(packet, dict):
            return None
        from ..research.repair_routing import FIELD_BOUND_PROTOCOLS, ROUTING_PROTOCOLS
        if packet.get('review_routing_protocol') in FIELD_BOUND_PROTOCOLS:
            from ..policy.reopening import editable_fields
            versions = [packet['target'], *packet.get('upstream', [])]
            for i, route in enumerate((candidate.get('repair_routing') or {}).get('blockers', [])):
                if not isinstance(route, dict) or not isinstance(route.get('affected_fields'), list):
                    continue
                for owner, version in enumerate(versions):
                    if route.get('responsible_version') != version.get('version_id'):
                        continue
                    prefix = 'packet:/target/payload/' if owner == 0 else f'packet:/upstream/{owner - 1}/payload/'
                    for j, field in enumerate(route['affected_fields']):
                        if not isinstance(field, str) or not field.startswith(prefix):
                            continue
                        name = field[len(prefix):]
                        if name in editable_fields(version['kind']) and name in version.get('payload', {}):
                            route['affected_fields'][j] = name
                            changes.append({'rule': 'verified_route_field_name',
                                'path': ['repair_routing', 'blockers', i, 'affected_fields', j],
                                'before': field, 'after': name})
        # The historical wire omitted this declared reference position. Only
        # the original exact packet directory can supply its representation.
        from ..research.references import reference_aliases, PLAN_ROUTING_REFERENCE_FIELDS
        if (routing_aliases and packet.get('review_routing_protocol') in ROUTING_PROTOCOLS
                and isinstance(candidate.get('repair_routing'), dict)
                and candidate['repair_routing'].get('protocol') == packet.get('review_routing_protocol')
                and packet.get('target', {}).get('kind') == 'experiment_plan'
                and frozen and OutputContract.model_validate(frozen) == contract):
            aliases = reference_aliases(packet)
            if aliases == dict(contract.reference_aliases):
                verified = {alias:ref for alias,ref in aliases.items() if _valid_ref(ref, packet)}
                candidate, mapped = project_references(candidate, verified, PLAN_ROUTING_REFERENCE_FIELDS)
                routing_alias_changes = [{**change, 'rule':'frozen_plan_routing_reference_alias'} for change in mapped]
                changes.extend(routing_alias_changes)
        short_aliases = _short_evidence_aliases(packet, contract, frozen, field_aliases=field_aliases)
        fields = tuple(field for field in contract.reference_fields if field in REVIEW_REFERENCE_FIELDS)
        if short_aliases and fields:
            candidate, mapped = project_references(
                candidate, {short: match[1] for short, match in short_aliases.items()}, fields)
            short_alias_changes = [
                {**change, "rule": "unique_packet_field_alias" if change["before"].startswith("f") else "unique_packet_evidence_alias",
                 "frozen_alias": short_aliases[change["before"]][0]}
                for change in mapped]
            changes.extend(short_alias_changes)
        valid = [item["reference"] for item in review_catalog(packet).values() if item["kind"] == "field"]
        replacements = {}

        def inspect(value):
            if isinstance(value, str) and value.startswith("packet:/") and not _valid_ref(value, packet):
                parts = value.split("/")
                matches = [ref for ref in valid if len(ref.split("/")) == len(parts) + 1 and
                           any(ref.split("/")[:index] + ref.split("/")[index + 1:] == parts
                               for index in range(3, len(ref.split("/")) - 1))]
                if len(matches) == 1:
                    replacements[value] = matches[0]
            elif isinstance(value, dict):
                for child in value.values():
                    inspect(child)
            elif isinstance(value, list):
                for child in value:
                    inspect(child)

        inspect(candidate)
        if replacements:
            candidate, mapped = project_references(candidate, replacements, REVIEW_REFERENCE_FIELDS)
            changes.extend({**change, "rule": "unique_packet_path"} for change in mapped)
        check_id_changes = _review_check_identities(candidate, contract, request, packet)
        changes.extend(check_id_changes)
    from .output_diagnostics import project_explanations
    candidate, annotations, annotated = project_explanations(candidate, contract)
    if annotations:
        metadata["explanatory_annotations"] = annotations
        changes.extend(annotated)
    # An undeclared field grants no executable or scientific authority. Preserve
    # it in the interpretation receipt instead of resampling a complete report.
    # Frozen machine echoes remain subject to their exact binding checks.
    from .output_catalog import _MODELS, _AUTHORS
    from .output_diagnostics import unknown_fields
    registered = (contract.role in _MODELS or contract.role in {'policy_selection', 'policy_audit',
        'research_reviewer', 'research_arbiter', 'output_correction'} or contract.role.startswith('topic_') or
        contract.role in {'policy_author_' + kind for kind in _AUTHORS})
    unconsumed = []
    empty = []
    if registered:
        from .output_diagnostics import project_undeclared, project_empty_collections
        candidate, unconsumed = project_undeclared(candidate, contract)
        if unconsumed:
            metadata['unconsumed_fields'] = unconsumed
            changes.extend({'rule': 'undeclared_field_retained', **item} for item in unconsumed)
        candidate, empty = project_empty_collections(candidate, contract)
        if empty:
            metadata['unconsumed_collection_members'] = empty
            changes.extend({'rule': 'frozen_empty_collection', **item} for item in empty)
    return {'payload': candidate, 'metadata': metadata, 'changes': changes,
            'recovery_protocol': (PLAN_ROUTING_REFERENCE_VERSION if routing_alias_changes else
                SOURCE_SECTION_ID_VERSION if section_id_changes else
                REVIEW_CHECK_ID_VERSION if check_id_changes else
                EMPTY_COLLECTION_VERSION if empty else UNCONSUMED_VERSION if unconsumed else REVIEW_PACKET_ECHO_VERSION if packet_echo else
                ATOMIZER_LIMITATION_VERSION if limitation_changes else
                FIELD_ALIAS_VERSION if any(c['rule'] == 'unique_packet_field_alias' for c in short_alias_changes) else
                EVIDENCE_ALIAS_VERSION if short_alias_changes else
                'output-explanatory-projection/v1' if annotations else PROJECTION_VERSION)}


def recover_projection(raw, contract, request):
    """Return a complete schema-valid interpretation, or retain the original error."""
    projected = projection_candidate(raw, contract, request)
    if projected is None:
        return None
    candidate, metadata, changes = (projected[key] for key in ('payload', 'metadata', 'changes'))
    try:
        value = decode_output(candidate, contract)
    except OutputIssue:
        interpreted = _review_reference_contract(contract, request)
        if interpreted is None:
            return None
        try:
            value = decode_output(candidate, interpreted)
        except OutputIssue:
            return None
        changes.append({'rule': 'verified_packet_reference_domains',
            'original_schema_sha256': digest(contract.output_schema),
            'interpreted_schema_sha256': digest(interpreted.output_schema)})
        return {**value, 'metadata': {**metadata, **value['metadata']},
                'changes': [*changes, *value['changes']],
                'recovery_protocol': REVIEW_REFERENCE_VERSION}
    if not changes:
        return None
    return {**value, "metadata": {**metadata, **value["metadata"]},
            "changes": [*changes, *value["changes"]],
            "recovery_protocol": projected['recovery_protocol']}
