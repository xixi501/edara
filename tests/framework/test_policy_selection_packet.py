"""Offline packet and receipt checks; fixtures establish no scientific validity."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import OutputIssue, decode_output
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.audit_recovery import preview_recovery
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import OfferSelection, PolicyOffer, offers_from_view
from edara.framework.policy.selection_packet import (
    LEGACY_PACKET_VERSION, PACKET_VERSION, REVISION_PACKET_VERSION, contains_offer, saved_selection_request, selection_packet, task_schema,
    visible_offers,
)
from tests.framework.test_execution_operations import _job
from tests.framework.test_output_execution import db, _http_transport
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_audit_receipt_continuation import (
    HistoricalAuditClient, continuation, financial_state, frozen_origin, run_original,
)
from tests.framework.test_research_versions import research


def _plain(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def test_bounded_projection_keeps_claim_index_and_exact_detail_access_without_mutating_source():
    observation = _view()
    observation['mandate']['idea_portfolio'] = {'supervision_protocol': 'bounded-design/v1'}
    observation['evidence'][0].update(quote='An exact source quotation.' * 100,
                                    payload={'method': 'Original full method.' * 100})
    before = deepcopy(observation)
    frozen = offers_from_view(observation)
    packet = selection_packet(frozen, observation)
    evidence = packet['observation']['evidence'][0]
    assert packet['observation']['decision_projection_protocol'] == 'bounded-decision/v1'
    assert evidence['claim'] == before['evidence'][0]['claim']
    assert 'quote' not in evidence and 'payload' not in evidence
    assert evidence['detail_ref']['target'] == evidence['evidence_id']
    assert observation == before


def _view(sections=2):
    return {"mandate": {"active": True, "version_id": "mandate-fixture", "allowed_actions": [
        "inspect", "admit_evidence", "seek_evidence", "conclude", "request_user_input"]},
        "research": {"topic_contract": {"version_id": "contract-fixture", "payload": {}}, "artifacts": []},
        "budget": {"remaining_microusd": 100_000}, "observation_id": "observation-fixture",
        "scientific_snapshot_token": "frozen-fixture", "problems": [],
        "evidence": [{"evidence_id": "evidence-fixture", "claim": "A bounded observation.", "status": "admitted"}],
        "source_states": [{"paper_id": "paper-fixture", "sections": [
            {"section_id": f"section-{index}", "title": "Observed section", "atomized": False}
            for index in range(sections)]}],
        "runtime": {"executions": [{"execution_id": "execution-old", "status": "completed",
            "config": {"mode": "live", "model_config": {"source": "frozen fixture configuration"}},
            "command": {"kind": "policy", "reason": "Prior permitted work"}, "budget": {"outstanding_hold_microusd": 0}}]}}


def _inline(frozen, observation, repair_error=None):
    catalog = frozen[0].catalog if frozen else {}
    return {"offers": [offer.public() for offer in frozen],
            "references": {key: {name: value for name, value in item.items() if name != "id"}
                           for key, item in catalog.items()},
            "observation": deepcopy(observation), "repair_error": repair_error}


def _selected(frozen):
    offer = next(item for item in frozen if item.enabled and item.action == "inspect")
    return {"offer_id": offer.offer_id, "reason": "Read the exact supplied material before drawing a conclusion.",
            "research_task": {"purpose": "Inspect the frozen source content."}}


def test_revision_context_only_enters_new_packet_and_does_not_change_action_schema():
    view = _view()
    offers = offers_from_view(view)
    old = selection_packet(offers, view)
    view['revision_context'] = {'protocol': 'revision-context/v1', 'complete_history': False,
        'attempts': [{'version_id': 'version-current', 'base_version_id': 'version-prior',
            'intent': {'proposed_change': 'Repair the measured contrast.'}, 'changed_paths': ['/measurement'],
            'subsequent_review': [{'applicability': 'current_blocker'}]}]}
    assert selection_packet(offers, view) == old
    new = selection_packet(offers, view, version=REVISION_PACKET_VERSION)
    assert new['offers'] == old['offers'] and new['task_schemas'] == old['task_schemas']
    assert new['observation']['revision_context'] == view['revision_context']
    from edara.framework.policy.selection_packet import verify_saved_selection
    saved = {'user': json.dumps(new)}
    assert verify_saved_selection(saved, offers, view)
    changed = deepcopy(view); changed['revision_context']['attempts'][0]['changed_paths'] = []
    with pytest.raises(FrameworkError): verify_saved_selection(saved, offers, changed)


@pytest.mark.parametrize('version', [None, LEGACY_PACKET_VERSION, PACKET_VERSION, REVISION_PACKET_VERSION])
@pytest.mark.parametrize('schema_kind', ['legacy', 'unstructured'])
def test_frozen_question_schema_replays_without_accepting_schema_or_input_changes(version, schema_kind):
    from edara.framework.policy.action_contract import legacy_question_schema, unstructured_question_schema
    from edara.framework.policy.selection_packet import verify_saved_selection
    old_schema = (legacy_question_schema if schema_kind == 'legacy' else unstructured_question_schema)()
    view = _view()
    current = offers_from_view(view)
    old = [o.model_copy(update={'task_schema': old_schema})
           if o.action == 'request_user_input' else o for o in current]
    packet = _plain(_inline(old, view) if version is None else selection_packet(old, view, version=version))
    saved = {'user': json.dumps(packet)}
    before = deepcopy(saved)
    replay = verify_saved_selection(saved, current, view)
    assert saved == before
    question = next(o for o in replay if o.action == 'request_user_input')
    assert question.task_schema == old_schema
    assert 'requirements' in next(o for o in current if o.action == 'request_user_input').task_schema['properties']
    from edara.framework.policy.offers import offer_to_decision
    selection = {'offer_id': question.offer_id, 'reason': 'A fixed request',
        'research_task': {'question': 'Supply a resource', 'status': 'needs_resources', 'requirements': [{'kind': 'model'}]}}
    if schema_kind == 'legacy':
        with pytest.raises(FrameworkError):
            offer_to_decision(question, selection)
    else:
        assert offer_to_decision(question, selection).parameters['requirements'] == [{'kind': 'model'}]
    changed = deepcopy(view); changed['budget']['remaining_microusd'] += 1
    with pytest.raises(FrameworkError):
        verify_saved_selection(saved, offers_from_view(changed), changed)
    # Even a self-consistently rehashed historical schema cannot add authority.
    mutated = deepcopy(packet)
    target = next(o for o in mutated['offers'] if o['action'] == 'request_user_input')
    from edara.framework.execution.store import digest
    schema = deepcopy(task_schema(mutated, target)); schema['additionalProperties'] = True
    if version is None:
        target['task_schema'] = schema
    else:
        old_ref = target['task_schema_ref']; del mutated['task_schemas'][old_ref]
        target['task_schema_ref'] = 'schema-' + digest(schema)
        mutated['task_schemas'][target['task_schema_ref']] = schema
    with pytest.raises(FrameworkError):
        verify_saved_selection({'user': json.dumps(mutated)}, current, view)


@pytest.mark.parametrize('schema_kind', ['legacy', 'unstructured'])
def test_paid_legacy_selection_reuses_original_response_after_question_schema_change(db, monkeypatch, schema_kind):
    from edara.framework.policy.action_contract import legacy_question_schema, unstructured_question_schema
    old_schema = (legacy_question_schema if schema_kind == 'legacy' else unstructured_question_schema)()
    view = _view(); current = offers_from_view(view)
    old = [o.model_copy(update={'task_schema': old_schema})
           if o.action == 'request_user_input' else o for o in current]
    selected = _selected(old)
    sent = _http_transport(monkeypatch, selected)
    client = HistoricalAuditClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind='legacy-menu-fixture', budget_microusd=100_000):
        _job(db, 'legacy-policy')
        packet = selection_packet(old, view, version=LEGACY_PACKET_VERSION)
        client.complete_json('Frozen historical policy instructions', json.dumps(packet), job_id='legacy-policy', kind='policy_selection')
        from edara.framework.execution.service import RuntimeService
        budget = RuntimeService(db.conn).budget()
        original = deepcopy(saved_selection_request(client, 'legacy-policy'))
        result = PolicyModel(LiveModelClient(db, _profile(), budget_microusd=100_000)).select(
            [o.model_dump(mode='json') for o in current], view, job_id='legacy-policy')
        assert result.model_dump(mode='json') == selected and len(sent) == 1
        assert RuntimeService(db.conn).budget() == budget
        assert saved_selection_request(client, 'legacy-policy') == original


def test_shared_schemas_deduplicate_exact_content_without_merging_different_constraints():
    observation = _view()
    matching = [item for item in visible_offers(offers_from_view(observation), observation) if item.action == "inspect"][:2]
    changed_schema = deepcopy(matching[0].task_schema)
    changed_schema["properties"]["purpose"]["minLength"] = 40
    frozen = [*matching, matching[0].model_copy(update={"offer_id": "offer-different-constraint", "task_schema": changed_schema})]
    before, original_offers = deepcopy(observation), [item.model_dump(mode="json") for item in frozen]
    packet = selection_packet(frozen, observation)
    assert packet["packet_version"] == PACKET_VERSION and len(packet["task_schemas"]) == 2
    assert packet["offers"][0]["task_schema_ref"] == packet["offers"][1]["task_schema_ref"]
    assert packet["offers"][2]["task_schema_ref"] != packet["offers"][0]["task_schema_ref"]
    assert all("task_schema" not in offer for offer in packet["offers"])
    assert observation == before and [item.model_dump(mode="json") for item in frozen] == original_offers
    assert packet["observation"]["evidence"] == observation["evidence"]
    assert packet["observation"]["runtime"]["executions"] == []
    legacy = selection_packet(frozen, observation, version=LEGACY_PACKET_VERSION)
    assert legacy["observation"]["runtime"]["executions"][0]["config"]["detail_refs"]
    assert packet["references"] and all("id" not in item for item in packet["references"].values())
    for encoded, original in zip(_plain(packet)["offers"], frozen):
        assert task_schema(packet, encoded) == original.task_schema
        assert contains_offer(_plain(packet), _plain(original.public()))
    contract = contract_for_call("policy_selection", json.dumps(packet))
    valid = {"offer_id": frozen[0].offer_id, "reason": "A reason", "research_task": {"purpose": "Short purpose"}}
    assert decode_output(valid, contract)["payload"] == valid
    with pytest.raises(OutputIssue):
        decode_output({**valid, "offer_id": frozen[2].offer_id}, contract)


@pytest.mark.parametrize("fault", ["digest", "reference", "missing", "inline_shadow", "version"])
def test_shared_schema_reference_corruption_is_rejected_before_output_validation(fault):
    frozen = offers_from_view(_view())
    packet = _plain(selection_packet(frozen, _view()))
    offer = next(item for item in packet["offers"] if item["enabled"])
    reference = offer["task_schema_ref"]
    if fault == "digest":
        packet["task_schemas"][reference]["description"] = "Changed after the content identity was frozen"
    elif fault == "reference":
        offer["task_schema_ref"] = "schema-unbound"
    elif fault == "missing":
        del packet["task_schemas"][reference]
    elif fault == "inline_shadow":
        offer["task_schema"] = {"type": "object"}
    else:
        packet["packet_version"] = "policy-selection-packet/unknown"
    with pytest.raises(FrameworkError) as failure:
        task_schema(packet, offer)
    assert failure.value.code == "output_contract_missing"
    with pytest.raises(FrameworkError):
        contract_for_call("policy_selection", json.dumps(packet))


def test_contains_offer_checks_all_public_bindings_for_old_and_shared_packets():
    observation = _view()
    frozen = offers_from_view(observation)
    expected = _plain(frozen[0].public())
    for packet in (_plain(_inline(frozen, observation)), _plain(selection_packet(frozen, observation))):
        assert contains_offer(packet, expected)
        for field, value in (("enabled", not expected['enabled']), ("budget_microusd", 123), ("target_ref", "unbound-ref")):
            changed = deepcopy(expected)
            changed[field] = value
            assert not contains_offer(packet, changed)


def test_actual_http_wire_uses_shared_schema_packet_and_real_output_contract(db, monkeypatch):
    observation = _view(100)
    frozen = offers_from_view(observation)
    selected = _selected(visible_offers(frozen, observation))
    sent = _http_transport(monkeypatch, selected)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    before = deepcopy(observation)
    with execution_scope(db, kind="offline-policy-packet", budget_microusd=100_000):
        _job(db, "policy-job")
        result = PolicyModel(client).select([item.model_dump(mode="json") for item in frozen], observation, job_id="policy-job")
        operation = OperationService(db.conn).get(client.last_call_id)
    body = sent[0]
    packet = json.loads(body["messages"][-1]["content"])
    assert result == OfferSelection.model_validate(selected) and len(sent) == 1
    assert body["response_format"] == {"type": "json_object"}
    assert packet["packet_version"] == PACKET_VERSION and packet["task_schemas"]
    assert len(packet["task_schemas"]) < len(packet["offers"])
    assert all("task_schema_ref" in item and "task_schema" not in item for item in packet["offers"])
    assert operation["request"]["output_contract"]["role"] == "policy_selection"
    assert operation["request"]["output_contract"]["wire_version"] == "selection-catalog/v1"
    assert '"oneOf"' not in body["messages"][0]["content"]
    assert operation["prepared"]["input_bound"] == len(canonical(body).encode()) + 1024
    assert len(canonical(packet)) < len(canonical(_inline(frozen, observation)))
    assert observation == before


@pytest.mark.parametrize("historical", [False, True, "shared-v1"])
def test_original_selection_request_replays_exactly_and_rejects_changed_inputs(db, monkeypatch, historical):
    observation = _view()
    frozen = offers_from_view(observation)
    serialized = [item.model_dump(mode="json") for item in frozen]
    selected = _selected(frozen if historical else visible_offers(frozen, observation))
    sent = _http_transport(monkeypatch, selected)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    model = PolicyModel(client)
    with execution_scope(db, kind="offline-original-selection", budget_microusd=100_000):
        _job(db, "policy-job")
        if historical:
            old_client = HistoricalAuditClient(db, _profile(), budget_microusd=100_000)
            historical_packet = (selection_packet(frozen, observation, version=LEGACY_PACKET_VERSION)
                                 if historical == "shared-v1" else _inline(frozen, observation))
            old_client.complete_json("Exact historical Policy instructions", json.dumps(historical_packet),
                                     job_id="policy-job", kind="policy_selection")
            assert json.loads(saved_selection_request(client, "policy-job")["user"]).get("packet_version") == (
                LEGACY_PACKET_VERSION if historical == "shared-v1" else None)
        else:
            assert model.select(serialized, observation, job_id="policy-job").model_dump(mode="json") == selected
        original = saved_selection_request(client, "policy-job")
        raw = [dict(item) for item in db.fetchall("SELECT * FROM execution_raw_responses")]
        fees = [dict(item) for item in db.fetchall("SELECT * FROM execution_settlements")]
        monkeypatch.setattr(client, "prepare_json", lambda *args, **kwargs: pytest.fail("A saved operation must retain its original wire"))
        assert model.select(serialized, observation, job_id="policy-job").model_dump(mode="json") == selected
        assert saved_selection_request(client, "policy-job") == original
        operation_id = client.last_call_id
        changed_observation = deepcopy(observation)
        changed_observation["evidence"][0]["claim"] = "A scientifically different observation."
        changed_offers = deepcopy(serialized)
        next(item for item in changed_offers if item["offer_id"] == selected["offer_id"])["summary"] = "A different selected task."
        for current_offers, current_observation, repair_error in (
                (serialized, changed_observation, None), (changed_offers, observation, None),
                (serialized, observation, "Different correction context")):
            with pytest.raises(FrameworkError) as failure:
                model.select(current_offers, current_observation, job_id="policy-job", repair_error=repair_error)
            assert failure.value.code == "operation_identity_conflict"
    with execution_scope(db, kind="offline-selection-continuation", budget_microusd=0):
        _job(db, "consumer-job")
        assert client.resume_operation(operation_id, job_id="consumer-job") == selected
        assert model.select(serialized, observation, job_id="consumer-job").model_dump(mode="json") == selected
        assert saved_selection_request(client, "consumer-job") == original
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_raw_responses")] == raw
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_settlements")] == fees


class _HistoricalSelectionPolicy(PolicyModel):
    """Build a genuinely inline historical packet, without the new projection."""
    packet_version = None

    def select(self, offers, observation, *, repair_error=None, job_id=None):
        frozen = [PolicyOffer.model_validate(item) for item in offers]
        packet = (_inline(frozen, observation, repair_error) if self.packet_version is None else
                  selection_packet(frozen, observation, repair_error, version=self.packet_version))
        raw = self.client.complete_json("Exact historical Policy selection instructions",
            json.dumps(packet, ensure_ascii=False, sort_keys=True),
            job_id=job_id, kind="policy_selection")
        return OfferSelection.model_validate(raw)


class _HistoricalSharedSelectionPolicy(_HistoricalSelectionPolicy):
    packet_version = LEGACY_PACKET_VERSION


@pytest.mark.parametrize("historical", [False, True, "shared-v1"])
def test_audit_receipt_continuation_verifies_both_inline_and_shared_selection_packets(research, monkeypatch, historical):
    import tests.framework.test_policy_audit_receipt_continuation as fixture
    db = research[0]
    with monkeypatch.context() as original_code:
        if historical:
            original_code.setattr(fixture, "PolicyModel", _HistoricalSharedSelectionPolicy if historical == "shared-v1" else _HistoricalSelectionPolicy)
            original_code.setattr(fixture, "LiveModelClient", HistoricalAuditClient)
        old, step, failed, sent, _, profile = run_original(research, original_code)
    assert failed["status"] == "audit_failed"
    original = saved_selection_request(LiveModelClient(db, profile, budget_microusd=0), step["decision_job_id"])
    packet = json.loads(original["user"])
    assert packet.get("packet_version") == ({False: PACKET_VERSION, True: None, "shared-v1": LEGACY_PACKET_VERSION}[historical])
    if historical is True:
        assert "output_contract" not in original and "model_projection" not in packet["observation"]
    elif historical == "shared-v1":
        assert packet["observation"]["model_projection"]["version"] == "policy-observation/v1"
    else:
        assert packet["observation"]["model_projection"]["version"] == "policy-observation/v3"
    before, money = frozen_origin(db, old, step), financial_state(db)
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        preview = preview_recovery(db.conn, step["step_id"])
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    assert preview["model_calls_required_for_recovery"] == 0 and db.conn.total_changes == changes
    monkeypatch.delenv(profile.credential_env, raising=False)
    restored, dispatcher = continuation(db, old, step, profile)
    result = restored.run()
    assert result["status"] == "inconclusive" and len(dispatcher.dispatched) == 1
    assert sent == ["selection", "audit"] and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 2
    assert frozen_origin(db, old, step) == before and financial_state(db) == money


def test_current_shared_packet_audit_keeps_raw_and_local_processing_receipts(research, monkeypatch):
    db = research[0]
    _, step, result, sent, _, _ = run_original(research, monkeypatch, automatic=True)
    assert result["status"] == "inconclusive" and sent == ["selection", "audit"]
    request = db.fetchone("SELECT request_json FROM calls WHERE kind='policy_selection'")["request_json"]
    assert json.loads(json.loads(request)["user"])["packet_version"] == PACKET_VERSION
    assert json.loads(step["audit_raw_json"])["risk_note"] is None
    receipt = json.loads(step["audit_json"])["compilation"]["output_processing"]
    saved = db.fetchone("SELECT processor_version FROM execution_processing WHERE processing_id=?", (receipt["processing_id"],))
    assert saved["processor_version"].startswith("structured-output-processing/v1:")
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 2


def _rehashed_offer(offer, catalog):
    from edara.framework.execution.store import digest
    candidate = offer.model_copy(update={"catalog": catalog})
    payload = candidate.model_dump(mode="json")
    identity = {key: item for key, item in payload.items()
                if key not in {"offer_id", "summary", "task_schema", "protocol", "scientific_route"}}
    if candidate.scientific_route:
        identity["scientific_route"] = candidate.scientific_route
    return candidate.model_copy(update={"offer_id": "offer-" + digest(identity)[:32]})


def test_scoped_offer_catalog_verifies_packet_and_rejects_catalog_tampering(research):
    from edara.framework.policy.offers import offer_catalog, reference_catalog
    from edara.framework.policy.research_observation import snapshot
    from edara.framework.policy.selection_packet import verify_selected_packet
    from tests.framework.test_policy_research_loop import seed_design_problems
    from tests.framework.test_research_versions import approve, idea_request, promotion

    db, scientific, contract = research[:3]
    first = scientific.create_version(idea_request(contract))
    other = scientific.create_version(idea_request(contract, artifact="other-idea", key="other-idea",
        payload={**first["payload"], "mechanism": "Vary allocation timing to distinguish a separate bounded mechanism."}))
    approve(db, scientific, first)
    scientific.promote(promotion(scientific, first))
    science = seed_design_problems(db, scientific, contract, first)
    seed_design_problems(db, scientific, contract, other)
    view = snapshot(db.conn, budget_microusd=100_000)

    offers = offers_from_view(view)
    method_offer = next(item for item in offers if item.action == "author_artifact"
                        and item.artifact_kind == "method" and item.parent_versions == (first["version_id"],)
                        and item.enabled)
    full_catalog = reference_catalog(view)
    assert method_offer.catalog != full_catalog

    saved = {"user": json.dumps(_plain(selection_packet(offers, view)))}
    assert verify_selected_packet(saved, method_offer.model_dump(mode="json"), view) == method_offer

    # Historical unfiltered receipts and pre-downstream-family receipts still verify cleanly.
    for old_catalog in (
        full_catalog,
        offer_catalog(full_catalog, view, action=method_offer.action, operation=method_offer.operation,
                      kind=method_offer.artifact_kind, target=method_offer.target_version,
                      parents=method_offer.parent_versions, params=method_offer.parameters,
                      bind_downstream_family=False),
    ):
        historical = _rehashed_offer(method_offer, old_catalog)
        historical_saved = {"user": json.dumps(_plain(selection_packet([historical], view)))}
        assert verify_selected_packet(historical_saved, historical.model_dump(mode="json"), view) == historical

    # Stale catalog mismatch without rehashing offer_id is rejected.
    with pytest.raises(FrameworkError) as mismatch:
        verify_selected_packet(saved, {**method_offer.model_dump(mode="json"), "catalog": full_catalog}, view)
    assert mismatch.value.code == "operation_identity_conflict"

    # Fabricated, mutated, or arbitrarily pruned catalogs are rejected even when self-consistently rehashed.
    own_family = science.family_for(first["version_id"])
    own_alias = next(k for k, v in method_offer.catalog.items()
                     if v["kind"] == "problem" and any(p["problem_id"] == v["id"] and p["family_id"] == own_family
                                                       for p in view["problems"]))
    first_alias, first_entry = next(iter(method_offer.catalog.items()))
    tampered_catalogs = [
        {**method_offer.catalog, "p99": {"kind": "problem", "id": "fabricated-problem", "label": "Fabricated"}},
        {**method_offer.catalog, first_alias: {**first_entry, "id": first_entry["id"] + "-tampered"}},
        {k: v for k, v in method_offer.catalog.items() if k != own_alias},
    ]
    for bad_catalog in tampered_catalogs:
        forged = _rehashed_offer(method_offer, bad_catalog)
        forged_saved = {"user": json.dumps(_plain(selection_packet([forged], view)))}
        with pytest.raises(FrameworkError) as failure:
            verify_selected_packet(forged_saved, forged.model_dump(mode="json"), view)
        assert failure.value.code == "operation_identity_conflict"


from tests.framework.test_research_rounds import research as round_research


def test_atom_evidence_batch_scoped_catalog_verifies_and_rejects_unfiltered_catalog(round_research):
    from edara.framework.policy import research_scope
    from edara.framework.policy.atom_evidence import atom_binding, limits
    from edara.framework.policy.offers import reference_catalog
    from edara.framework.policy.selection_packet import verify_selected_packet
    from tests.framework.test_policy_offers import view as make_offer_view

    db = round_research[0]
    observation = make_offer_view(round_research)
    observation.update(
        task_constraint_protocol="mainline-task/v3",
        research_scope=research_scope.focused(),
        atom_evidence_targets=[atom_binding(db.conn, key) for key in ("e1", "e2")],
        atom_evidence_limits=limits(),
        atom_evidence_needs=[],
        core_evidence_budget={
            "stage": {"queries": 0},
            "usage": {key: {"queries": 0, "rounds": 0, "evaluations": 0, "latest_verdict": None}
                      for key in ("e1", "e2")},
        },
    )
    offers = offers_from_view(observation)
    batch = next(item for item in offers if item.operation == "atom_evidence_batch" and item.enabled)
    full_catalog = reference_catalog(observation)
    assert batch.catalog != full_catalog and set(batch.catalog)

    saved = {"user": json.dumps(_plain(selection_packet(offers, observation)))}
    assert verify_selected_packet(saved, batch.model_dump(mode="json"), observation) == batch

    forged = _rehashed_offer(batch, full_catalog)
    forged_saved = {"user": json.dumps(_plain(selection_packet([forged], observation)))}
    with pytest.raises(FrameworkError) as failure:
        verify_selected_packet(forged_saved, forged.model_dump(mode="json"), observation)
    assert failure.value.code == "operation_identity_conflict"


def test_recent_paper_inspection_exposes_unread_section_admission_offers():
    observation = _view(sections=3)
    observation["pagination"] = {
        "literature_hits": {"item_ids": [], "inspected_order": 0, "limit": 12},
        "sources": {"item_ids": ["paper-fixture"], "limit": 12},
        "sections": {"item_ids": ["section-0"], "limit": 1},
    }
    observation["recent_steps"] = [
        {
            "step_id": "inspect-paper",
            "action": "inspect",
            "status": "done",
            "result_json": json.dumps({
                "paper_id": "paper-fixture",
                "sections": [{"section_id": "section-2", "atomized": 0}],
            }),
        }
    ]
    frozen = offers_from_view(observation)
    visible = visible_offers(frozen, observation)
    admit_sections = {tuple(o.parameters.get("section_ids", ())) for o in visible if o.operation == "read_sections"}
    inspect_sections = {tuple(o.parameters.get("section_ids", ())) for o in visible if o.operation == "section"}
    assert ("section-2",) in inspect_sections
    assert ("section-2",) in admit_sections
    assert ("section-1",) not in admit_sections


def test_bounded_v2_cache_packet_compacts_orders_static_prefix_and_replays(db, monkeypatch):
    from edara.framework.policy.selection_packet import (
        CACHE_PACKET_VERSION, verify_saved_selection, verify_selected_packet,
    )

    observation = _view(sections=2)
    observation["mandate"]["idea_portfolio"] = {
        "protocol": "candidate-comparison/v2",
        "oversight_protocol": "research-design/v3",
        "supervision_protocol": "bounded-design/v2",
    }
    observation["research"]["topic_contract"] = {
        "version_id": "contract-fixture",
        "payload": {
            "topic": "Fixed topic text",
            "requirement_basis_inputs": {"item-" + str(i): "input " * 20 for i in range(10)},
            "constraint_records": [{"constraint_id": "c-1", "summary": "Short constraint", "extra": "verbose " * 30}],
        },
    }
    observation["research"]["artifacts"] = [
        {
            "artifact_id": "idea-1",
            "version_id": "idea-v1",
            "revision_number": 1,
            "kind": "idea",
            "payload": {"title": "Idea 1", "mechanism": "M " * 200, "huge_table": ["x" * 100 for _ in range(10)]},
            "dependencies": [],
            "eligibility": {
                "qualification": "eligible",
                "search_obligations": {"protocol": "p", "completed": True, "dependency_paths": [["idea-v1"], ["a"], ["b"], ["c"]]},
                "advisory_findings": ["adv-1", "adv-2", "adv-3"],
            },
            "requirements": [{"requirement_id": f"req-{i}", "status": "satisfied", "summary": "s " * 60} for i in range(4)],
        },
        {
            "artifact_id": "method-1",
            "version_id": "method-v1",
            "revision_number": 1,
            "kind": "method",
            "payload": {"title": "Method 1", "mechanism": "Core method", "steps": ["step " * 100 for _ in range(5)]},
            "dependencies": [{"version_id": "idea-v1", "kind": "idea"}],
            "eligibility": {"qualification": "undetermined"},
            "requirements": [],
        },
    ]
    observation["atom_evidence_needs"] = [
        {
            "need_id": "need-1",
            "target": {"atom_id": "ev-0"},
            "history_format": "atom-evidence-history/v2",
            "history": [
                {
                    "job_id": "atom-job-1",
                    "ordinal": 1,
                    "status": "done",
                    "result": {
                        "new_fact_count": 3,
                        "search": {"query_results": [{"job_id": "q-job-1", "query": "test"}]},
                        "reads": [{"status": "done", "paper_id": "p-1", "evidence": ["x"] * 20} for _ in range(5)],
                        "cards": [
                            {"evidence_id": "ev-contra", "actual_relation": "contradicts", "review_verdict": "accepted", "reason": "Contradiction"},
                            {"evidence_id": "ev-rej", "actual_relation": "supports", "review_verdict": "rejected", "reason": "Rejected noise"},
                            *[{"evidence_id": f"ev-sup-{i}", "actual_relation": "supports", "review_verdict": "accepted", "reason": "S " * 60} for i in range(8)],
                        ],
                    },
                }
            ],
        }
    ]
    observation["atom_evidence_limits"] = {"usage": {"rounds": 1}}
    before = deepcopy(observation)

    frozen = offers_from_view(observation)
    card_offer = next((o for o in frozen if o.action == "inspect" and o.operation == "atom_history" and o.parameters.get("identity") == "ev-sup-0"), None)
    assert card_offer is not None
    job_offer = next((o for o in frozen if o.action == "inspect" and o.operation == "atom_history" and o.parameters.get("identity") == "atom-job-1"), None)
    assert job_offer is not None
    selected = _selected(visible_offers(frozen, observation))
    sent = _http_transport(monkeypatch, selected)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="offline-policy-v7", budget_microusd=100_000):
        _job(db, "policy-v7")
        PolicyModel(client).select([item.model_dump(mode="json") for item in frozen], observation, job_id="policy-v7")
    user_wire = sent[0]["messages"][-1]["content"]
    delivered = json.loads(user_wire)
    assert delivered["packet_version"] == CACHE_PACKET_VERSION
    assert delivered["observation"]["decision_projection_protocol"] == "bounded-decision/v2"
    assert not any(o["offer_id"] == card_offer.offer_id for o in delivered["offers"])
    assert any(o["offer_id"] == job_offer.offer_id for o in delivered["offers"])
    assert list(delivered.keys())[:2] == ["packet_version", "observation"]
    obs_keys = list(delivered["observation"].keys())
    assert obs_keys.index("mandate") < obs_keys.index("research") < obs_keys.index("atom_evidence_limits") < obs_keys.index("budget")
    cards = delivered["observation"]["atom_evidence_needs"][0]["history"][0]["result"]["cards"]
    assert any(c["evidence_id"] == "ev-contra" for c in cards)
    assert all(c["evidence_id"] != "ev-rej" for c in cards)
    assert delivered["observation"]["research"]["artifacts"][0]["payload"]["omitted_keys"] == ["huge_table"]
    assert contract_for_call("policy_selection", user_wire).wire_version == "selection-catalog/v1"
    saved = {"user": user_wire, "output_contract": contract_for_call("policy_selection", user_wire).model_dump(mode="json", by_alias=True)}
    assert verify_saved_selection(saved, frozen, observation)
    chosen_offer = next(item for item in frozen if item.enabled and item.action == "inspect")
    assert verify_selected_packet(saved, chosen_offer.model_dump(mode="json"), observation) == chosen_offer

    # Mutating volatile budget/atom_evidence_limits preserves static byte prefix through mandate/research
    obs2 = deepcopy(observation)
    obs2["budget"]["remaining_microusd"] = 42_000
    obs2["atom_evidence_limits"]["usage"]["rounds"] = 2
    pkt2 = selection_packet(frozen, obs2, version=CACHE_PACKET_VERSION)
    wire2 = json.dumps(pkt2, ensure_ascii=False, sort_keys=False, separators=(",", ":"))
    cut = user_wire.index('"atom_evidence_limits"')
    assert user_wire[:cut] == wire2[:cut]
    assert observation == before
