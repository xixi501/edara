"""Frozen guidance must not expand authority or replace a paid decision."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.guidance import VERSION, system_prompt
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.runtime import freeze_runtime_config
from edara.framework.policy.selection_packet import saved_selection_request, selection_packet, visible_offers
from tests.framework.test_execution_operations import _job
from tests.framework.test_output_execution import db, _http_transport
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_audit_receipt_continuation import HistoricalAuditClient
from tests.framework.test_policy_selection_packet import _view, _selected


def test_saved_selection_uses_original_request(db, monkeypatch):
    view = _view()
    offers = offers_from_view(view)
    selected = _selected(visible_offers(offers, view))
    sent = _http_transport(monkeypatch, selected)
    client = HistoricalAuditClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="guidance-replay", budget_microusd=100_000):
        _job(db, "saved-policy")
        client.complete_json("Historical instructions", json.dumps(selection_packet(offers, view)),
                             job_id="saved-policy", kind="policy_selection")
        request = deepcopy(saved_selection_request(client, "saved-policy"))
        before = RuntimeService(db.conn).budget()
        result = PolicyModel(LiveModelClient(db, _profile(), budget_microusd=100_000),
                             guidance_version=VERSION).select(
            [o.model_dump(mode="json") for o in offers], view, job_id="saved-policy")
        assert result.model_dump(mode="json") == selected
        assert saved_selection_request(client, "saved-policy") == request
        assert RuntimeService(db.conn).budget() == before
        assert len(sent) == 1


def test_new_guidance_keeps_exact_menu_and_response_schema(db, monkeypatch):
    view = _view()
    offers = offers_from_view(view)
    selected = _selected(visible_offers(offers, view))
    sent = _http_transport(monkeypatch, selected)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="guidance-new", budget_microusd=100_000):
        _job(db, "new-policy")
        result = PolicyModel(client, guidance_version=VERSION).select(
            [o.model_dump(mode="json") for o in offers], view, job_id="new-policy")
        request = saved_selection_request(client, "new-policy")
        assert json.loads(request["user"]) == json.loads(json.dumps(selection_packet(offers, view)))
        assert result.model_dump(mode="json") == selected
        assert request["system"] == system_prompt(view, VERSION)
        assert request["system"] != system_prompt(view)
        assert len(sent) == 1


@pytest.mark.parametrize("version", ["", "goal-context/v99", 1, {}, False])
def test_unknown_guidance_fails_before_runtime_build(version):
    with pytest.raises(FrameworkError, match="Unknown frozen Policy guidance"):
        freeze_runtime_config({"runtime_config_schema": "execution-config/v1",
                               "policy_guidance_version": version})


def test_guidance_version_is_frozen():
    config = freeze_runtime_config({"policy_guidance_version": VERSION})
    assert freeze_runtime_config(config) == config
    assert config["policy_guidance_version"] == VERSION
