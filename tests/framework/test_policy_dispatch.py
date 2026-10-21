from __future__ import annotations

from edara.framework.p1a.db import Database
from edara.framework.p2.db import ensure_schema as ensure_p2
from edara.framework.policy import dispatch as dispatch_module
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.models import PolicyDecision


def _workspace(tmp_path):
    db = Database(tmp_path / "research.db")
    ensure_p2(db)
    db.execute("INSERT INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,status,created_at) "
               "VALUES(?,?,?,?,?,?,?)", ("ref-1", "paper-1", "Paper", "0" * 64, str(tmp_path / "p.pdf"),
                                        "ingested", "now"))
    db.conn.commit()
    db.close()


def test_dispatch_p2_uses_corpus_and_runner(tmp_path, monkeypatch):
    _workspace(tmp_path)
    seen = {}

    class FakeP2:
        def __init__(self, workspace, papers, **kwargs):
            seen["papers"] = papers
            seen["kwargs"] = kwargs
            self.closed = False

        def run(self):
            return {"status": "done", "papers": len(seen["papers"])}

        def close(self):
            self.closed = True

    monkeypatch.setattr(dispatch_module, "P2Runner", FakeP2)
    result = Dispatcher(tmp_path, mode="fake", p2_clients={"atomize": object()}).dispatch(
        PolicyDecision(action="dispatch", role="p2", budget_microusd=1000, reason="P2 incomplete"))
    assert result["status"] == "done"
    assert len(seen["papers"]) == 1


def test_dispatch_supplement_uses_pending_request(tmp_path, monkeypatch):
    _workspace(tmp_path)
    db = Database(tmp_path / "research.db")
    ensure_p2(db)
    db.execute("INSERT INTO p2_supplement_requests(request_id,trigger,target_kind,target_id,query,reason,"
               "max_results,budget_microusd,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("p2sup-test", "coverage_gap", "idea", "idea-1", "q", "r", 1, 1000, "proposed", "now", "now"))
    db.conn.commit()
    db.close()
    seen = {}

    def fake_run_request(workspace, request_id, **kwargs):
        seen["request"] = request_id
        return {"status": "done"}

    monkeypatch.setattr(dispatch_module, "run_request", fake_run_request)
    result = Dispatcher(tmp_path, mode="fake", supplement_search=object()).dispatch(
        PolicyDecision(action="dispatch", role="supplement", budget_microusd=1000, reason="pending"))
    assert result["status"] == "done"
    assert seen["request"] == "p2sup-test"
