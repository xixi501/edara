"""Versioned Policy wire projection; original observations and offers stay intact."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import digest, has_table, rows
from .observation_projection import AUTHOR_HANDOFF_PROTOCOL, USER_RESPONSE_PROTOCOL

LEGACY_PACKET_VERSION = "policy-selection-packet/v1"
SHARED_PACKET_VERSION = "policy-selection-packet/v2"
FEEDBACK_PACKET_VERSION = "policy-selection-packet/v3"
CURRENT_TASK_PACKET_VERSION = "policy-selection-packet/v4"
PACKET_VERSION = "policy-selection-packet/v5"
REVISION_PACKET_VERSION = "policy-selection-packet/v6"
CACHE_PACKET_VERSION = "policy-selection-packet/v7"
MULTI_PAPER_PACKET_VERSION = "policy-selection-packet/v8"
_CACHE_PACKET_VERSIONS = {CACHE_PACKET_VERSION, MULTI_PAPER_PACKET_VERSION}
ALL_PACKET_VERSIONS = {
    LEGACY_PACKET_VERSION,
    SHARED_PACKET_VERSION,
    FEEDBACK_PACKET_VERSION,
    CURRENT_TASK_PACKET_VERSION,
    PACKET_VERSION,
    REVISION_PACKET_VERSION,
    CACHE_PACKET_VERSION,
    MULTI_PAPER_PACKET_VERSION,
}
PAGE_SIZE = 12


def task_schema(packet, offer):
    """Read a shared schema, or the exact inline form of a historical request."""
    if packet.get("packet_version") is None:
        if not isinstance(offer.get("task_schema"), dict):
            raise FrameworkError("output_contract_missing", "Historical offer has no inline task schema")
        return offer["task_schema"]
    if packet["packet_version"] not in ALL_PACKET_VERSIONS:
        raise FrameworkError("output_contract_missing", "Unsupported saved Policy packet projection")
    reference = offer.get("task_schema_ref")
    schema = packet.get("task_schemas", {}).get(reference)
    if (not isinstance(schema, dict) or reference != "schema-" + digest(schema)
            or "task_schema" in offer):
        raise FrameworkError("output_contract_missing", "Shared task schema is missing or does not match its frozen content identity")
    return schema


def contains_offer(packet, expected):
    """Verify old/new delivery without weakening the frozen Offer binding."""
    if packet.get("packet_version") is None:
        return expected in packet.get("offers", [])
    for offer in packet.get("offers", []):
        if offer.get("offer_id") != expected["offer_id"]:
            continue
        restored = {key: value for key, value in offer.items() if key != "task_schema_ref"}
        restored["task_schema"] = task_schema(packet, offer)
        projected = dict(expected)
        if packet.get("packet_version") in ALL_PACKET_VERSIONS - {LEGACY_PACKET_VERSION}:
            projected["task_schema"] = _visible_schema(expected["task_schema"], expected,
                                                        set(packet.get("references", {})))
        return restored == projected
    return False


def _legacy_selection_packet(frozen, observation, repair_error=None):
    from .observation_projection import compact_policy_observation
    schemas, offers = {}, []
    for item in frozen:
        public = item.public()
        schema = public.pop("task_schema")
        reference = "schema-" + digest(schema)
        schemas[reference] = schema
        offers.append({**public, "task_schema_ref": reference})
    catalog = frozen[0].catalog if frozen else {}
    return {"packet_version": LEGACY_PACKET_VERSION, "offers": offers, "task_schemas": schemas,
            "references": {key: {k: v for k, v in value.items() if k != "id"} for key, value in catalog.items()},
            "observation": compact_policy_observation(observation), "repair_error": repair_error}


def _visible_schema(schema, offer, aliases):
    """Narrow reference choices only; transaction bindings remain on the Offer."""
    from copy import deepcopy
    from .action_contract import reference_fields, INPUT_CONTRACT
    result = deepcopy(schema)
    for field in reference_fields(offer["action"], offer.get("operation", ""), input_contract=INPUT_CONTRACT,
                                 disposition_contract=offer.get("disposition_contract"), artifact_kind=offer.get("artifact_kind")):
        parent = result
        for key in field.schema_path[:-1]:
            if not isinstance(parent, dict) or key not in parent:
                parent = None
                break
            parent = parent[key]
        if parent is None or field.schema_path[-1] not in parent:
            continue  # Historical task models have their own frozen shape.
        node = parent[field.schema_path[-1]]
        if isinstance(node, dict) and isinstance(node.get("enum"), list):
            allowed = [key for key in node["enum"] if key in aliases]
            parent[field.schema_path[-1]] = {**node, "enum": allowed} if allowed else False
    return result


def _page_ids(view, name, items, key):
    page = view.get("pagination", {}).get(name, {})
    if "item_ids" in page:
        return set(page["item_ids"])
    return {item[key] for item in items[:PAGE_SIZE] if item.get(key)}


def visible_offers(frozen, observation, *, include_card_history=True):
    """Keep decision actions and exact displayed material pages, not all history."""
    pages = observation.get("pagination", {})
    opened = [(page["inspected_order"], name) for name, page in pages.items() if "inspected_order" in page]
    active_directory = min(opened)[1] if opened else "literature_hits" if observation.get("literature_hits") else "sections"
    hits = _page_ids(observation, "literature_hits", observation.get("literature_hits", []), "hit_id") if active_directory == "literature_hits" else set()
    evidence = _page_ids(observation, "evidence", observation.get("evidence", []), "evidence_id") if active_directory == "evidence" else set()
    sources = _page_ids(observation, "sources", observation.get("source_states", []), "paper_id")
    sections = _page_ids(observation, "sections", observation.get("section_directory", []), "section_id") if active_directory == "sections" else set()
    if active_directory == "sections" and not observation.get("section_directory"):
        section_list = [s for p in observation.get("source_states", []) if p.get("paper_id") in sources
                        for s in p.get("sections", []) if s.get("section_id")]
        sections = {s["section_id"] for s in section_list[:PAGE_SIZE]}
    searches = _page_ids(observation, "search_history", observation.get("search_history", []), "job_id") if active_directory == "search_history" else set()
    windows = observation.get("strategy_windows", [])
    routes = (_page_ids(observation, "strategy_windows", windows[-PAGE_SIZE:], "window_id")
              if active_directory == "strategy_windows" else {w.get("window_id") for w in windows[-1:]})
    current_versions = {v["version_id"] for v in observation.get("research", {}).get("artifacts", [])}
    current_ids = current_versions | {p.get("problem_id") for p in observation.get("problems", [])}
    current_ids |= {x.get("version_id") for x in observation.get("technical_pending", [])}
    current_ids |= {x.get("execution_id") for x in observation.get("runtime", {}).get("executions", [])
                    if x.get("status") in {"queued", "running", "waiting", "paused", "draining"}}
    current_ids |= {identity for name, page in pages.items()
                    if name == active_directory and name in {"outcomes", "policy_steps", "executions", "sources"}
                    for identity in page.get("item_ids", [])}
    current_ids |= {f.get("family_id") for f in observation.get("families", []) if f.get("active")}
    current_ids |= {s["paper_id"] for g in observation.get("run_requirements", {}).get("query_groups", [])
                    for s in g.get("processed_sources", [])}
    # Exact latest inspection remains actionable even when outside a default page.
    for step in observation.get("recent_steps", []):
        if step.get("action") != "inspect" or step.get("status") not in {"done", "done_recovered", None}:
            continue
        result = step.get("result_json") or {}
        try:
            result = json.loads(result) if isinstance(result, str) else result
        except ValueError:
            continue
        if not isinstance(result, dict):
            continue
        for item in (result, result.get("source", {}), result.get("item", {}), result.get("evidence", {})):
            if isinstance(item, dict):
                current_ids.update(item[k] for k in ("hit_id", "paper_id", "evidence_id", "version_id", "section_id")
                                   if isinstance(item.get(k), str))
        current_ids.update(item["section_id"] for item in result.get("sections", [])
                           if isinstance(item, dict) and isinstance(item.get("section_id"), str))
        query_result = result.get("query_result") or {}
        # A deliberately opened query page must expose its returned sources,
        # including older hits outside the default literature page. These IDs
        # still select only already-frozen Offers/catalog entries below.
        for identities in (result.get("inspected_source_ids", []),
                           query_result.get("hit_ids", []) if isinstance(query_result, dict) else []):
            if isinstance(identities, (list, tuple)):
                current_ids.update(identity for identity in identities if isinstance(identity, str))
        break
    from .observation_projection import _need_closed
    open_atom_history_ids = set()
    for need in observation.get("atom_evidence_needs", []):
        if _need_closed(need) or need.get("history_format") != "atom-evidence-history/v2":
            continue
        for record in need.get("history", []):
            if record.get("job_id"):
                open_atom_history_ids.add(record["job_id"])
            result = record.get("result") or {}
            for query in (result.get("search") or {}).get("query_results", []):
                identity = query.get("job_id") or query.get("search_job_id")
                if identity:
                    open_atom_history_ids.add(identity)
            if include_card_history:
                for card in result.get("cards", []):
                    if card.get("evidence_id"):
                        open_atom_history_ids.add(card["evidence_id"])
    selected = []
    for offer in frozen:
        target = offer.target_version or offer.parameters.get("identity") or offer.parameters.get("hit_id") or offer.parameters.get("document_sha256")
        section_ids = set(offer.parameters.get("section_ids", []))
        if offer.action == "inspect":
            visible = bool(offer.parameters.get("collection") or target in current_ids and not section_ids
                           or (offer.operation == "atom_history" and target in open_atom_history_ids))
            visible |= (offer.operation == "source" and target in hits or
                        offer.operation == "evidence" and target in evidence or
                        offer.operation == "search_results" and target in searches or
                        offer.operation == "upload" or bool(section_ids & (sections | current_ids)))
        elif offer.action == "admit_evidence":
            visible = (offer.operation == "read_upload" or target in hits or target in current_ids or
                       bool(section_ids & (sections | current_ids)) or "recover_original_source_operation" in offer.blocking_reasons)
        elif offer.action == "conclude" and offer.parameters.get("scope", {}).get("level") == "route":
            visible = offer.parameters["scope"].get("strategy_window_id") in routes
        else:
            visible = True
        if visible:
            selected.append(offer)
    return selected


_TOP_ORDER = ("packet_version", "observation", "references", "task_schemas", "offers", "menu", "repair_error")
_STATIC_SEMI_OBS_ORDER = (
    "schema_version", "offer_protocol", "offer_contract_version", "review_policy_version",
    "completion_target", "decision_projection_protocol", "evidence_body_access",
    "research_scope", "round_id", "task_constraint_protocol",
    "upstream_reopen_protocol", "author_review_routing",
    "preparation_responsibility", "preparation_guidance", "preparation_task_runtime",
    "recovery_guidance", "coverage_scope", "coverage_unavailable",
    "literature_preferences", "mandate", "search_directions", "revision_context",
    "staged_documents", "source_states", "section_directory", "evidence",
    "topic_core", "atom_evidence_needs", "evidence_assessments", "rq_evidence",
    "research",
    "literature_hits", "search_history",
    "problems", "requests", "responses", "author_handoffs", "author_handoff_guidance",
    "families", "strategy_windows", "candidates", "idea_portfolio",
    "run_requirements", "search_obligations", "research_tree", "pagination",
)
_VOLATILE_OBS_ORDER = (
    "core_evidence_budget", "research_round", "search_limits", "atom_evidence_limits", "atom_evidence_targets",
    "plan_repair_routing", "budget", "search_availability",
    "active_candidate_artifact_ids", "research_blockers",
    "runtime", "technical_pending", "source_pending", "output_pending",
    "recent_steps", "outcomes", "latest_inspection", "current_task", "focus",
    "research_goals", "historical_context", "historical_pending",
    "plan_reopen_candidates", "selection_explanations", "model_projection",
)


def _canonicalize(value):
    if isinstance(value, dict):
        return {k: _canonicalize(value[k]) for k in sorted(value)}
    if isinstance(value, list):
        return [_canonicalize(item) for item in value]
    return value


def order_selection_packet_for_cache(packet):
    """Order packet keys static-first for KV prefix cache reuse while sorting inner maps deterministically."""
    canonical = _canonicalize(packet)
    obs = canonical.get("observation")
    if isinstance(obs, dict):
        research = obs.get("research")
        if isinstance(research, dict):
            r_order = ("topic_contract", "review_policy_version", "selection_revision", "current_selection", "artifacts")
            r_first = [k for k in r_order if k in research]
            r_rest = sorted(k for k in research if k not in set(r_first))
            obs["research"] = {k: research[k] for k in [*r_first, *r_rest]}
        first = [k for k in _STATIC_SEMI_OBS_ORDER if k in obs]
        last = [k for k in _VOLATILE_OBS_ORDER if k in obs]
        last_set, first_set = set(last), set(first)
        middle = sorted(k for k in obs if k not in first_set and k not in last_set)
        canonical["observation"] = {k: obs[k] for k in [*first, *middle, *last]}
    top_first = [k for k in _TOP_ORDER if k in canonical]
    top_rest = sorted(k for k in canonical if k not in set(top_first))
    return {k: canonical[k] for k in [*top_first, *top_rest]}


def selection_packet(frozen, observation, repair_error=None, *, version=PACKET_VERSION,
                     author_handoff_protocol=AUTHOR_HANDOFF_PROTOCOL, user_response_protocol=USER_RESPONSE_PROTOCOL):
    if version not in {REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS} and 'revision_context' in observation:
        # Even a projection's source hash must remain identical for old wires.
        observation = {key: value for key, value in observation.items() if key != 'revision_context'}
    if version == LEGACY_PACKET_VERSION:
        return _legacy_selection_packet(frozen, observation, repair_error)
    if version not in ALL_PACKET_VERSIONS - {LEGACY_PACKET_VERSION}:
        raise FrameworkError("output_contract_missing", "Unsupported Policy packet projection")
    from .observation_projection import compact_bounded_decision_v2, compact_decision_observation
    selected = visible_offers(frozen, observation, include_card_history=(version not in _CACHE_PACKET_VERSIONS))
    catalog = {}
    for offer in frozen:
        for key, item in offer.catalog.items():
            catalog.setdefault(key, item)
    needed = {key for key, item in catalog.items() if item.get("kind") in {"problem", "evidence", "version", "rq", "search", "search_group"}}
    needed.update(ref for entry in catalog.values() for ref in entry.get('returned_source_refs', []))
    if version in {CURRENT_TASK_PACKET_VERSION, PACKET_VERSION, REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS}:
        needed.update(key for key, item in catalog.items() if item.get('kind') == 'design_trigger')
    if version in {FEEDBACK_PACKET_VERSION, CURRENT_TASK_PACKET_VERSION, PACKET_VERSION, REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS}:
        from .review_feedback import current_packet
        if version in {CURRENT_TASK_PACKET_VERSION, PACKET_VERSION, REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS}:
            from .current_state import wire_view
            current_view = wire_view(observation)
        else:
            current_view = observation
        current = current_packet(current_view.get('problems', []))
        active_problems = {p['problem_id'] for p in current['problems']}
        needed -= {key for key, item in catalog.items() if item.get('kind') == 'problem' and item.get('id') not in active_problems}
    for offer in selected:
        public = offer.public()
        needed.update(x for x in [public.get("target_ref"), *public.get("parent_refs", []), *public.get("section_refs", [])] if x)
    references = {key: {k: v for k, v in item.items() if k != "id"} for key, item in catalog.items() if key in needed}
    schemas, offers = {}, []
    for offer in selected:
        public = offer.public()
        schema = _visible_schema(public.pop("task_schema"), public, needed)
        reference = "schema-" + digest(schema)
        schemas[reference] = schema
        offers.append({**public, "task_schema_ref": reference})
    projected = compact_decision_observation(observation, atom_summary=version in {PACKET_VERSION, REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS},
                                            author_handoff_protocol=author_handoff_protocol,
                                            user_response_protocol=user_response_protocol)
    if version in {FEEDBACK_PACKET_VERSION, CURRENT_TASK_PACKET_VERSION, PACKET_VERSION, REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS}:
        projected.update(current)
        if isinstance(projected.get('science'), dict):
            projected['science'].update(current_packet(projected['science'].get('problems', [])))
    if version in {CURRENT_TASK_PACKET_VERSION, PACKET_VERSION, REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS}:
        # Compact legacy history first, then remove every stale narrative route.
        for key in ('current_task','projection','plan_reopen_candidates','qualified_reopen_protocol','historical_context','historical_pending'):
            if key in observation: projected[key] = observation[key]
        projected = wire_view(projected)
    if version in {REVISION_PACKET_VERSION, *_CACHE_PACKET_VERSIONS}:
        from copy import deepcopy
        projected["revision_context"] = deepcopy(observation.get("revision_context", {"protocol": "revision-context/v1", "attempts": [], "complete_history": False}))
    from .supervision import enabled as supervised
    if supervised(observation) or version in _CACHE_PACKET_VERSIONS:
        # Decision navigation keeps claims and identities. Exact quotations and
        # payloads remain in the frozen observation and native item inspections.
        projected['decision_projection_protocol'] = (
            'bounded-decision/v3' if version == MULTI_PAPER_PACKET_VERSION else
            'bounded-decision/v2' if version == CACHE_PACKET_VERSION else 'bounded-decision/v1'
        )
        projected['evidence'] = [{key: value for key, value in item.items()
            if key in {'evidence_id', 'claim', 'kind', 'paper_id', 'section_id', 'status'}} |
            {'detail_ref': {'action': 'inspect', 'target': item['evidence_id']}}
            for item in projected.get('evidence', [])]
        projected['evidence_body_access'] = 'Evidence entries are claim indexes. Inspect exact evidence for quotes and payloads before judging support.'
        if version in _CACHE_PACKET_VERSIONS:
            projected = compact_bounded_decision_v2(projected, multi_paper=(version == MULTI_PAPER_PACKET_VERSION))
    packet = {"packet_version": version, "offers": offers, "task_schemas": schemas,
              "references": references, "observation": projected,
              "menu": {"total_offers": len(frozen), "visible_offers": len(selected),
                       "omitted_offers": len(frozen) - len(selected),
                       "material_access": "Use the advertised directory pages to reveal exact actions; omitted entries remain stored."},
              "repair_error": repair_error}
    return order_selection_packet_for_cache(packet) if version in _CACHE_PACKET_VERSIONS else packet


def verify_saved_selection(saved, frozen, observation, repair_error=None):
    """Replay never substitutes a saved answer for different caller inputs."""
    packet = json.loads(saved["user"])
    if saved.get('output_contract') is not None:
        # Contract-bound saved calls own their delivered schema. Recheck envelope bindings,
        # not today's task-model schema definitions. The R2 request/receipt hash
        # remains the authority for this immutable saved request.
        from ..execution.output_contract import OutputContract
        from ..execution.output_catalog import _selection
        original=OutputContract.model_validate(saved['output_contract'])
        delivered_schema=OutputContract(role='policy_selection',schema=_selection(packet),semantic_validator=original.semantic_validator)
        if original.output_schema!=delivered_schema.output_schema:
            raise FrameworkError('operation_identity_conflict','Saved schema does not match the original output contract')
        entries={item['offer_id']:item for item in packet.get('offers',[])}
        frozen=[item.model_copy(update={'task_schema':task_schema(packet,entries[item.offer_id])})
                if item.offer_id in entries else item for item in frozen]
    # Question schemas predate conditional resource requirements. Their content-addressed
    # wire schema is the contract: recognize that exact historical shape only,
    # then still compare the complete menu, observation and repair input below.
    from .action_contract import legacy_question_schema, unstructured_question_schema, QuestionTask
    historical = (legacy_question_schema(), unstructured_question_schema())
    current = QuestionTask.model_json_schema()
    delivered = {item["offer_id"]: item for item in packet.get("offers", [])}
    replay = []
    for item in frozen:
        original = delivered.get(item.offer_id)
        if (item.action == "request_user_input" and original
                and item.task_schema == current and task_schema(packet, original) in historical):
            item = item.model_copy(update={"task_schema": task_schema(packet, original)})
        replay.append(item)
    frozen = replay
    if packet.get("packet_version") is None:
        catalog = frozen[0].catalog if frozen else {}
        expected = {"offers": [item.public() for item in frozen],
                    "references": {key: {k: v for k, v in value.items() if k != "id"} for key, value in catalog.items()},
                    "observation": observation, "repair_error": repair_error}
    elif packet["packet_version"] in ALL_PACKET_VERSIONS:
        expected = selection_packet(frozen, observation, repair_error, version=packet["packet_version"],
            author_handoff_protocol=packet.get('observation', {}).get('model_projection', {}).get('author_handoff_protocol'),
            user_response_protocol=packet.get('observation', {}).get('model_projection', {}).get('user_response_protocol'))
    else:
        raise FrameworkError("operation_identity_conflict", "Unknown original Policy packet version")
    if packet != json.loads(json.dumps(expected, ensure_ascii=False)):
        raise FrameworkError("operation_identity_conflict", "Original Policy input differs from this requested observation or offers")
    return frozen


def verify_selected_packet(saved, selected, observation, repair_error=None):
    """Bind one selected Offer to its delivered, immutable decision packet.

    This read proof grants no dispatch authority. New actions still use today's
    Offers and verify_saved_selection; unrelated old menu entries are not replayed.
    The caller must additionally verify the original R2 request/raw/profile receipt.
    """
    from .offers import PolicyOffer, offer_catalog, reference_catalog
    offer = PolicyOffer.model_validate(selected)
    if not offer.enabled or offer.blocking_reasons:
        raise FrameworkError('operation_identity_conflict','The original selected Offer must have been enabled')
    value = offer.model_dump(mode='json')
    identity = {key:item for key,item in value.items()
                if key not in {'offer_id','summary','task_schema','protocol','scientific_route'}}
    if offer.scientific_route:
        identity['scientific_route'] = offer.scientific_route
    if offer.offer_id != 'offer-' + digest(identity)[:32]:
        raise FrameworkError('operation_identity_conflict','The selected transaction bindings differ from their content identity')
    research = observation.get('research') or {}
    mandate = observation.get('mandate') or {}
    expected = {'contract_version':(research.get('topic_contract') or {}).get('version_id'),
        'mandate_version':mandate.get('version_id'),'observation_id':observation.get('observation_id'),
        'observation_revision':observation.get('scientific_snapshot_token',''),
        'expected_selection_revision':research.get('selection_revision',0),
        'expected_active_path_revision':(observation.get('research_tree') or {}).get('active_path_revision')}
    if any(getattr(offer,key) != item for key,item in expected.items()):
        raise FrameworkError('operation_identity_conflict','Selected bindings do not belong to the original observation')
    catalog = reference_catalog(observation)
    scope_args = dict(
        action=offer.action,
        operation=offer.operation,
        kind=offer.artifact_kind,
        target=offer.target_version,
        parents=offer.parent_versions,
        params=offer.parameters,
    )
    valid_catalogs = [offer_catalog(catalog, observation, **scope_args)]
    if not offer.target_version:
        valid_catalogs.append(offer_catalog(catalog, observation, bind_downstream_family=False, **scope_args))
    valid_catalogs.append(offer_catalog(catalog, observation, scoped_problems=False, bind_downstream_family=False, **scope_args))
    if offer.operation != 'atom_evidence_batch':
        valid_catalogs.append(catalog)
    if offer.catalog not in valid_catalogs:
        raise FrameworkError('operation_identity_conflict','Selected reference identities differ from the original observation directory')
    packet = json.loads(saved['user'])
    if (not contains_offer(packet,json.loads(json.dumps(offer.public())))
            or packet.get('repair_error') != repair_error
            or any(key not in catalog or entry != {k:v for k,v in catalog[key].items() if k!='id'}
                   for key,entry in packet.get('references',{}).items())):
        raise FrameworkError('operation_identity_conflict','The original delivered Offer, schema or reference directory changed')
    # Reuse the packet's existing versioned observation projection without
    # regenerating the historical menu through current action availability rules.
    projected = (observation if packet.get('packet_version') is None else
                 selection_packet([offer],observation,repair_error,version=packet['packet_version'],
                    author_handoff_protocol=packet.get('observation', {}).get('model_projection', {}).get('author_handoff_protocol'),
                    user_response_protocol=packet.get('observation', {}).get('model_projection', {}).get('user_response_protocol'))['observation'])
    if packet.get('observation') != json.loads(json.dumps(projected,ensure_ascii=False)):
        raise FrameworkError('operation_identity_conflict','The original observation differs from its delivered projection')
    return offer


def verify_executed_selection(saved, selected, observation, repair_error=None):
    """Historical requirement evidence only; never a new dispatch permission."""
    offer = verify_selected_packet(saved,selected,observation,repair_error)
    if offer.action not in {'seek_evidence','conclude'}:
        raise FrameworkError('operation_identity_conflict','A completed requirement needs an original search or disposition')
    return offer


def saved_selection_request(client, job_id):
    """Reprocessing a sent logical call must use its original wire messages."""
    db = getattr(client, "db", None)
    if not db or not getattr(client, "profile", None) or not has_table(db.conn, "execution_operations"):
        return None
    found = rows(db.conn, "SELECT o.request_json FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id "
        "WHERE c.kind='policy_selection' AND (o.job_id=? OR EXISTS (SELECT 1 FROM execution_continuations x "
        "WHERE x.operation_id=o.operation_id AND x.job_id=?))", (job_id, job_id))
    if len(found) > 1:
        raise FrameworkError("operation_identity_conflict", "One Policy slot has multiple original requests")
    return json.loads(found[0]["request_json"]) if found else None
