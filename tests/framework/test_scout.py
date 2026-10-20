from __future__ import annotations

import json
from pathlib import Path

from edara.framework.p1a.db import Database
from edara.framework.p1b.models import WorkItem
from edara.framework.p1b.search import FakeSearchClient
from edara.framework.scout.cli import main as scout_main
from edara.framework.scout.fake import heuristic_search
from edara.framework.scout.runner import ScoutRunner, plan_queries


def test_plan_queries_is_bounded(tmp_path):
    queries = plan_queries("The topic of this paper is 3D language field modeling.", max_queries=3)
    assert len(queries) == 3
    assert all("3D language field modeling" in query for query in queries)


def test_scout_deduplicates_and_never_admits_evidence(tmp_path):
    client = FakeSearchClient(heuristic_search)
    runner = ScoutRunner(tmp_path, client, mode="fake", max_results=4, max_queries=2)
    try:
        result = runner.run("3D language field modeling")
        assert result["status"] == "done"
        assert result["hits"] == 2
        assert result["evidence"] == 0
        assert runner.db.fetchone("SELECT COUNT(*) n FROM scout_hits")["n"] == 2
        assert runner.db.fetchone("SELECT COUNT(*) n FROM reference_uses")["n"] == 2
        assert runner.db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    finally:
        runner.close()


def test_scout_cli_fake(tmp_path, capsys):
    result = scout_main(["run", "--workspace", str(tmp_path), "--topic", "graph neural networks",
                         "--mode", "fake", "--max-queries", "2"])
    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["evidence"] == 0
    assert scout_main(["status", "--workspace", str(tmp_path)]) == 0
    assert scout_main(["references", "--workspace", str(tmp_path)]) == 0
