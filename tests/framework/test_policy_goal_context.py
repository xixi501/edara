"""Frozen guidance must not expand authority or replace a paid decision."""
from copy import deepcopy
import json
import hashlib

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.guidance import VERSION, VERSIONS, CALIBRATION_VERSION, RESPONSIBILITY_VERSION, system_prompt
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.runtime import freeze_runtime_config
from edara.framework.policy.selection_packet import PACKET_VERSION, REVISION_PACKET_VERSION, saved_selection_request, selection_packet, visible_offers
from tests.framework.test_execution_operations import _job
from tests.framework.test_output_execution import db, _http_transport
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_audit_receipt_continuation import HistoricalAuditClient
from tests.framework.test_policy_selection_packet import _view, _selected


@pytest.mark.parametrize('guidance_version', VERSIONS)
def test_saved_selection_uses_original_request(db, monkeypatch, guidance_version):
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
                             guidance_version=guidance_version).select(
            [o.model_dump(mode="json") for o in offers], view, job_id="saved-policy")
        assert result.model_dump(mode="json") == selected
        assert saved_selection_request(client, "saved-policy") == request
        assert RuntimeService(db.conn).budget() == before
        assert len(sent) == 1


@pytest.mark.parametrize('guidance_version', VERSIONS)
def test_new_guidance_keeps_exact_menu_and_response_schema(db, monkeypatch, guidance_version):
    view = _view()
    offers = offers_from_view(view)
    selected = _selected(visible_offers(offers, view))
    sent = _http_transport(monkeypatch, selected)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="guidance-new", budget_microusd=100_000):
        _job(db, "new-policy")
        result = PolicyModel(client, guidance_version=guidance_version).select(
            [o.model_dump(mode="json") for o in offers], view, job_id="new-policy")
        request = saved_selection_request(client, "new-policy")
        packet_version = (REVISION_PACKET_VERSION if guidance_version in
                          {CALIBRATION_VERSION, RESPONSIBILITY_VERSION} else PACKET_VERSION)
        delivered = json.loads(request["user"])
        assert delivered == json.loads(json.dumps(selection_packet(offers, view, version=packet_version)))
        assert delivered['offers'] == json.loads(json.dumps(selection_packet(offers, view)))['offers']
        assert result.model_dump(mode="json") == selected
        assert request["system"] == system_prompt(view, guidance_version)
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


def test_old_prompts_remain_exact_after_versioned_guidance_update():
    sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
    assert sha(system_prompt({})) == '6a10746ce2d2fd180eb325aedea0f0bcf6bf1422979992567d2fbc1938c25995'
    assert sha(system_prompt({}, VERSION)) == 'b9c1976d8e6a30fc621987cbff319154aa024a2b376c848b3344808e9c368b78'
    assert sha(system_prompt({'completion_target':'proposal_reviewed'}, VERSION)) == '97ba3159ae3145941b92f0ee49fb89ac17c3bbbf7035bd9c33c4bc9aebb2b329'
    assert sha(system_prompt({}, 'goal-context/v2')) == '30b35141d39e8339f11e6b655cf514db606966343e396e4e5cfe058a0c54665c'
    assert sha(system_prompt({}, 'goal-context/v3')) == '980ec54b921d07db4b42f0bd492db0423cd82a64fa7a48e50821061e9e0c801a'
    assert sha(system_prompt({}, 'goal-context/v4')) == '688b5c82f74e08bcf5b9013f1b713f3eb3cc87231d028bd25681929e84e1edb8'
