"""Model menus are bounded pages; stored evidence and original requests stay exact."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.action_contract import INPUT_CONTRACT, V2_INPUT_CONTRACT
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.selection_packet import (
    LEGACY_PACKET_VERSION, PACKET_VERSION, contains_offer, selection_packet, verify_saved_selection,
)
from edara.framework.policy.research_observation import _material_views, material_page, snapshot
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_policy_selection_packet import _view
from tests.framework.test_policy_material_window import _seed, _action
from tests.framework.test_research_versions import research, idea_request
from tests.framework.test_output_execution import db, _http_transport
from tests.framework.test_execution_operations import _job
from tests.framework.test_p1a_live_ledger import _profile


def large_view():
    view = _view(120)
    view["offer_contract_version"] = INPUT_CONTRACT
    view["material_window_version"] = "material-window/v1"
    view["literature_hits"] = [{"hit_id": f"hit-{i:03}", "title": f"Source {i}", "status": "reference"}
                               for i in range(300)]
    view["evidence"][0]["payload"] = {"conditions": ["Exact bounded conditions"],
                                      "limitations": ["No generalization outside this condition"]}
    view["pagination"] = {
        "literature_hits": {"cursor": "0", "first_cursor": "0", "next_cursor": "12", "previous_cursor": None,
                            "limit": 12, "total": 300, "item_ids": [f"hit-{i:03}" for i in range(12)]},
        "sections": {"cursor": "0", "first_cursor": "0", "next_cursor": "12", "previous_cursor": None,
                     "limit": 12, "total": 120, "item_ids": [f"section-{i}" for i in range(12)]},
        "sources": {"cursor": "0", "first_cursor": "0", "next_cursor": None, "previous_cursor": None,
                    "limit": 12, "total": 1, "item_ids": ["paper-fixture"]}}
    for name in ("evidence", "search_history", "outcomes", "executions", "policy_steps"):
        view["pagination"][name] = {"cursor": "0", "first_cursor": "0", "next_cursor": None,
                                    "previous_cursor": None, "limit": 12, "total": 0}
    version = {"version_id": "version-current", "artifact_id": "idea-current", "kind": "idea", "dependencies": [],
        "payload": {"title": "UNIQUE_SCIENCE_PAYLOAD", "prediction": "The contrast is prospective."},
        "evidence": deepcopy(view["evidence"]), "eligibility": {"qualification": "eligible", "review_bundle_id": "review-current"}}
    view["research"]["artifacts"] = [version]
    view["research"]["candidates"] = [deepcopy(version)]
    view["candidates"] = [{**deepcopy(version), "active": True}]
    view["families"] = [{"family_id": "family-current", "active": True, "version_ids": ["version-current"],
        "auto_revision_count": 7, "admissions": [{"input_snapshot": {"versions": [{"content": deepcopy(version)}],
        "old_material": "historical content " * 1000}} for _ in range(25)]}]
    view["problems"] = [{"problem_id": f"problem-{i}", "status": "unresolved", "text": f"Open scientific problem {i}"}
                        for i in range(20)]
    return view


def test_large_menu_is_paged_and_current_meaning_is_not_duplicated_or_lost():
    view = large_view()
    before = deepcopy(view)
    frozen = offers_from_view(view)
    packet = selection_packet(frozen, view)
    assert len(frozen) > 800
    assert packet["packet_version"] == PACKET_VERSION
    assert len(packet["offers"]) < 75
    assert packet["menu"]["omitted_offers"] > 700
    assert view == before
    wire = json.dumps(packet, ensure_ascii=False)
    assert wire.count("The contrast is prospective.") == 1
    assert "input_snapshot" not in wire and "historical content" not in wire
    assert {p["problem_id"] for p in packet["observation"]["problems"]} == {p["problem_id"] for p in view["problems"]}
    assert packet["observation"]["families"][0]["auto_revision_count"] == 7
    assert packet["observation"]["evidence"][0]["payload"] == view["evidence"][0]["payload"]
    visible = next(item for item in frozen if item.action == "admit_evidence" and item.parameters.get("hit_id") == "hit-005")
    hidden = next(item for item in frozen if item.action == "admit_evidence" and item.parameters.get("hit_id") == "hit-250")
    assert contains_offer(packet, visible.public())
    assert not contains_offer(packet, hidden.public())
    assert any(o.get("page", {}).get("cursor") == "12" for o in packet["offers"])
    assert len(wire) < len(json.dumps(selection_packet(frozen, view, version=LEGACY_PACKET_VERSION), ensure_ascii=False)) / 4


def test_legacy_packet_replays_original_projection_and_rejects_changed_inputs():
    view = _view(10)
    view["offer_contract_version"] = V2_INPUT_CONTRACT
    frozen = offers_from_view(view)
    original = selection_packet(frozen, view, version=LEGACY_PACKET_VERSION)
    assert original["packet_version"] == LEGACY_PACKET_VERSION
    saved = {"user": json.dumps(original)}
    verify_saved_selection(saved, frozen, view)
    changed = deepcopy(view)
    changed["budget"]["remaining_microusd"] += 1
    with pytest.raises(FrameworkError, match="differs"):
        verify_saved_selection(saved, frozen, changed)
    assert len(original["offers"]) == len(frozen)


def test_reading_later_source_page_exposes_exact_targets_and_previous_page(research):
    db, service, contract = research
    _seed(db, hits=80, sources=1)
    PolicyScienceService(db.conn).initialize()
    PolicyScienceService(db.conn).ensure_mandate(contract["version_id"])
    page = material_page(db.conn, "literature_hits", cursor="36", limit=12)
    _action(db, 1, {"page": page})
    view = snapshot(db.conn, budget_microusd=100_000)
    assert view["pagination"]["literature_hits"]["item_ids"] == [item["hit_id"] for item in page["items"]]
    frozen = offers_from_view(view)
    packet = selection_packet(frozen, view)
    for item in page["items"]:
        offered = next(o for o in frozen if o.action == "admit_evidence" and o.parameters.get("hit_id") == item["hit_id"])
        assert contains_offer(packet, offered.public())
    navigation = [o["page"]["cursor"] for o in packet["offers"] if o.get("page", {}).get("collection_ref") and
                  packet["references"][o["page"]["collection_ref"]]["label"] == "literature_hits"]
    assert {"0", "24", "48"} <= set(navigation)
    before = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        assert material_page(db.conn, "literature_hits", cursor="48", limit=12)["previous_cursor"] == "36"
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    assert db.conn.total_changes == before


def test_sections_directory_can_page_past_initial_section_actions(research):
    db, _, _ = research
    from edara.framework.execution.service import RuntimeService
    RuntimeService(db.conn).initialize()
    for index in range(40):
        db.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                   (f"paged-section-{index:02}", "p", index + 2, f"Section {index}", "Exact retained text", str(index), "now"))
    db.conn.commit()
    page = material_page(db.conn, "sections", cursor="24", limit=12)
    _action(db, 1, {"page": page})
    materials, pages = _material_views(db.conn, compact=True)
    assert pages["sections"]["item_ids"] == [item["section_id"] for item in page["items"]]
    view = _view(0)
    view.update(offer_contract_version=INPUT_CONTRACT, source_states=materials["sources"],
                section_directory=materials["sections"], pagination=pages)
    frozen = offers_from_view(view)
    packet = selection_packet(frozen, view)
    for item in page["items"]:
        offered = next(o for o in frozen if o.operation == "section" and item["section_id"] in o.parameters.get("section_ids", []))
        assert contains_offer(packet, offered.public())


def test_unseen_offer_cannot_be_chosen_by_guessing_its_identifier(db, monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.model import PolicyModel
    view = large_view()
    frozen = offers_from_view(view)
    hidden = next(o for o in frozen if o.action == "admit_evidence" and o.parameters.get("hit_id") == "hit-250")
    sent = _http_transport(monkeypatch, {"offer_id": hidden.offer_id,
        "reason": "Guess a material outside the delivered page", "research_task": {"purpose": "Read its body"}})
    client = LiveModelClient(db, _profile(), budget_microusd=1_000_000)
    with execution_scope(db, kind="isolated-menu-boundary", budget_microusd=1_000_000):
        _job(db, "policy-job")
        with pytest.raises(FrameworkError):
            PolicyModel(client).select([o.model_dump(mode="json") for o in frozen], view, job_id="policy-job")
    assert len(sent) == 1
    assert hidden.offer_id not in {o["offer_id"] for o in json.loads(sent[0]["messages"][-1]["content"])["offers"]}


def test_inspected_old_query_sources_have_exact_actions_outside_default_page(research):
    db, _, contract = research
    _seed(db, hits=80, sources=1)
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    result = {"status": "done", "kind": "search_results", "search_job_id": "old-query",
              "inspected_source_ids": ["hit-000", "not-a-stored-source"],
              "query_result": {"job_id": "old-query", "hit_ids": ["hit-001"]}}
    _action(db, 1, result)
    view = snapshot(db.conn, budget_microusd=100_000, recent_steps=[{
        "step_id": "old-query-inspection", "action": "inspect", "status": "done",
        "result_json": json.dumps(result)}])
    assert not {"hit-000", "hit-001"} & set(view["pagination"]["literature_hits"]["item_ids"])
    frozen = offers_from_view(view)
    packet = selection_packet(frozen, view)
    for identity in ("hit-000", "hit-001"):
        for action in ("inspect", "admit_evidence"):
            offer = next(o for o in frozen if o.action == action and
                         (o.parameters.get("hit_id") or o.parameters.get("identity")) == identity)
            assert contains_offer(packet, offer.public())
    assert all(item.get("label") != "not-a-stored-source" for item in packet["references"].values())

