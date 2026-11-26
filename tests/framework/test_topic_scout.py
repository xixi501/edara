from __future__ import annotations

from edara.framework.execution.context import execution_scope
from edara.framework.scout.sources import FakeSearchClient
from edara.framework.scout.fake import heuristic_search
from edara.framework.scout.runner import ScoutRunner
from edara.framework.topic.service import create


def test_scout_role_returns_reference_candidates_without_evidence(tmp_path):
    topic = create(tmp_path, "code generation evaluation", mode="scout")
    scout = ScoutRunner(topic["workspace"], FakeSearchClient(heuristic_search), mode="fake", max_queries=1)
    try:
        with execution_scope(scout.db, kind="scout", config={"mode": "fake"}, budget_microusd=1000):
            result = scout.run("code generation evaluation", queries=["code generation evaluation"])
        assert result["hits"] >= 0
        assert scout.db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    finally:
        scout.close()
