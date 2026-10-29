from __future__ import annotations

from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.models import PolicyDecision
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.scout.fake import heuristic_search
from edara.framework.topic.service import create


def test_scout_role_returns_reference_candidates_without_evidence(tmp_path):
    topic = create(tmp_path, "code generation evaluation", mode="scout")
    dispatcher = Dispatcher(topic["workspace"], mode="fake",
                            scout_search=FakeSearchClient(heuristic_search))
    dispatcher.dispatch(PolicyDecision(action="dispatch", role="plan_topic", budget_microusd=0,
                                       reason="fixture plan"))
    result = dispatcher.dispatch(PolicyDecision(action="dispatch", role="scout", target="code generation evaluation",
                                                budget_microusd=1000, reason="fixture"))
    assert result["status"] == "done"
    assert isinstance(result["hits"], list)
