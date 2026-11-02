"""Author input gaps must reach Policy without changing scientific authority."""
from copy import deepcopy
import json

import pytest

from edara.framework.policy.model import PolicyModel
from edara.framework.policy.observation_projection import ATOM_DECISION_PROJECTION, compact_decision_observation
from tests.framework.test_policy_observation_projection import policy_history


def view_with_handoff(reason="evidence_needed"):
    view = policy_history()
    handoff = {"base_version_id": "current-head", "needs_policy": reason,
        "reason": "The supplied packet lacks the versioned scoring inputs; do not invent them."}
    outcome = {"step_id": "author-source", "research_progress": "none", "independently_checked": False,
        "result": {"status": "needs_policy", "version_id": "current-head", "author_result": "unchanged",
                   "handoff": handoff}}
    view["outcomes"].append(outcome)
    view["recent_steps"].insert(0, {"step_id": "author-source", "action": "author_artifact", "status": "done",
        "result_json": json.dumps(outcome["result"])})
    return view, handoff


@pytest.mark.parametrize("reason", ["scope_change", "evidence_needed", "scientific_choice", "declined"])
@pytest.mark.parametrize("research_only", [False, True])
def test_policy_wire_preserves_author_handoff_and_original_authority(reason, research_only):
    view, handoff = view_with_handoff(reason)
    if research_only:
        view["research_scope"] = {"protocol": "edara.research-scope/candidate-v1"}
    original = deepcopy(view)

    class Captured(Exception):
        pass

    class CaptureClient:
        def complete_json(self, system, user, **kwargs):
            self.packet = json.loads(user)
            raise Captured

    client = CaptureClient()
    with pytest.raises(Captured):
        PolicyModel(client).select([], view)
    projected = client.packet["observation"]
    assert projected["outcomes"][-1]["result"]["handoff"] == handoff
    current = projected["author_handoffs"]
    assert len(current) == 1 and current[0]["handoff"] == handoff
    assert current[0]["step_id"] == "author-source" and current[0]["result_sha256"]
    assert projected["author_handoff_guidance"]
    assert projected["model_projection"]["author_handoff_protocol"] == "author-policy-handoff/v1"
    assert view == original
    assert projected["budget"] == original["budget"]
    assert projected["research"]["artifacts"][0]["requirements"] == original["research"]["artifacts"][0]["requirements"]
    assert compact_decision_observation(projected,
        atom_summary=projected["model_projection"]["version"] == ATOM_DECISION_PROJECTION) == projected
    if not research_only:
        assert projected["recent_steps"][0]["result"]["handoff"] == handoff


def test_current_handoff_survives_recent_window_but_not_changed_base_version():
    view, handoff = view_with_handoff()
    view["outcomes"].extend({"step_id": f"later-{i}", "result": {"status": "done"}} for i in range(6))
    projected = compact_decision_observation(view)
    assert all(item["step_id"] != "author-source" for item in projected["outcomes"])
    assert projected["author_handoffs"][0]["handoff"] == handoff
    view["research"]["artifacts"][0]["version_id"] = "new-head"
    assert compact_decision_observation(view)["author_handoffs"] == []


def test_current_handoff_uses_latest_exact_binding_and_keeps_old_wire_immutable():
    view, handoff = view_with_handoff()
    newer = deepcopy(view["outcomes"][-1])
    newer["step_id"] = "author-newer"
    newer["result"]["handoff"]["reason"] = "A more precise missing-input explanation."
    view["outcomes"].append(newer)
    wrong = deepcopy(newer)
    wrong["result"]["handoff"]["base_version_id"] = "unrelated-head"
    view["outcomes"].append(wrong)
    projected = compact_decision_observation(view)
    assert len(projected["author_handoffs"]) == 1
    assert projected["author_handoffs"][0]["step_id"] == "author-newer"
    assert projected["author_handoffs"][0]["handoff"] == newer["result"]["handoff"]
    historical = deepcopy(projected)
    historical.pop("author_handoffs")
    historical.pop("author_handoff_guidance")
    historical["model_projection"].pop("author_handoff_protocol")
    before = deepcopy(historical)
    assert compact_decision_observation(historical) == before
    assert historical == before and handoff["reason"].startswith("The supplied packet")


@pytest.mark.parametrize("protocol", [None, "author-policy-handoff/v1"])
def test_saved_policy_requests_verify_their_delivered_handoff_protocol(protocol):
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.policy.offers import offers_from_view
    from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection, verify_selected_packet

    view, _ = view_with_handoff()
    offers = offers_from_view(view)
    packet = selection_packet(offers, view, author_handoff_protocol=protocol)
    saved = {"system": "Frozen Policy instructions", "user": json.dumps(packet)}
    original = deepcopy(saved)
    assert verify_saved_selection(saved, offers, view) == offers
    selected = next(offer for offer in offers if offer.enabled)
    assert verify_selected_packet(saved, selected.model_dump(mode="json"), view) == selected
    assert saved == original
    projected = packet["observation"]
    assert ("author_handoffs" in projected) == bool(protocol)
    assert ("handoff" in projected["outcomes"][-1]["result"]) == bool(protocol)
    tampered = deepcopy(packet)
    tampered["observation"]["budget"]["remaining_microusd"] += 1
    with pytest.raises(FrameworkError, match="Original Policy input differs"):
        verify_saved_selection({**saved, "user": json.dumps(tampered)}, offers, view)
