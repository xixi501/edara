"""Extraction contract failures must reach Policy instead of becoming admissions."""
import pytest

from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.runner import SliceRunner
from edara.framework.scout.admission import AdmissionRunner


def test_slice_and_section_read_preserve_output_waiting(tmp_path, monkeypatch):
    paper = tmp_path / "source.md"
    paper.write_text("# Source\n\n## Observations\n\nA recorded observation has a clearly bounded comparison.\n", encoding="utf-8")
    def blocked(*args, **kwargs):
        raise OutputIssue("Missing scientific content", original_error="required field absent")
    monkeypatch.setattr("edara.framework.p1a.agents.Atomizer.run", blocked)
    runner = SliceRunner(tmp_path / "work", paper_path=paper, title="Source", client=object())
    try:
        with pytest.raises(OutputIssue):
            runner.run()
        record = runner.db.fetchone("SELECT status,result FROM jobs WHERE kind='atomize'")
        assert record["status"] == "blocked" and "required field absent" in record["result"]
        assert RuntimeService(runner.db.conn).executions()[0]["status"] == "waiting"
        section = dict(runner.db.fetchone("SELECT section_id,paper_id FROM sections LIMIT 1"))
    finally:
        runner.close()
    reader = AdmissionRunner(tmp_path / "work")
    try:
        with pytest.raises(OutputIssue):
            reader.run_sections(section["paper_id"], [section["section_id"]], mode="fake")
        assert all(r["status"] == "blocked" for r in reader.db.fetchall("SELECT status FROM jobs WHERE kind='atomize'"))
        assert reader.db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
        assert reader.db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 0
        assert all(r["status"] == "waiting" for r in RuntimeService(reader.db.conn).executions())
    finally:
        reader.close()
