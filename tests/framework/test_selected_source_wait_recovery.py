"""Completed partial extraction and source-local waits preserve required work."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.framework.execution.context import job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.agents import Atomizer,RuleReviewer
from edara.framework.policy import topic_core
from edara.framework.policy.entrypoints import start_job,finish_job
from edara.framework.policy.source_reading import required_source_waits,required_source_work_available
from tests.framework.test_core_source_selection import selected_round,research
from tests.framework.test_retained_liabilities import liability_rows


def partial_source(h):
    section=dict(h.db.fetchone("SELECT * FROM sections WHERE section_id='s'"))
    quote=section["text"]
    h.outputs.append({"atoms":[{"claim":quote,"mechanism":"The measured source mechanism",
        "conditions":[],"effect":"A bounded effect","limitations":[],"quote":quote}],
        "statements":[{"claim":"An unsupported statement","dataset":"","metric":"","baseline":"",
        "result":"","conditions":[],"limitations":[],"quote":"This purported quotation is absent from the source."}]})
    job=start_job(h.db,kind="atomize",phase="p1a",paper_id="p",payload={"section_id":"s"})
    with job_scope(h.db,job):
        result=Atomizer(h.db,h.client).run("p",section,job)
        call=h.client.last_call_id
        assert result["admitted"]==1 and result["rejected"]==1
        finish_job(h.db,job,status="partial",result=result)
    RuleReviewer(h.db).run("p")
    h.publish("paper_selection")
    draft=h.publish("core_sources_draft")
    h.publish("core_sources_review",draft["record_id"])
    return job,call,result["evidence_ids"][0]


def test_completed_partial_batch_reuses_only_exact_admitted_atom_without_a_send(selected_round):
    h=selected_round;job,call,identity=partial_source(h)
    history=liability_rows(h.db.conn,call)
    original_job=dict(h.db.fetchone("SELECT * FROM jobs WHERE job_id=?",(job,)))
    rejected=[dict(x) for x in h.db.fetchall("SELECT * FROM evidence WHERE job_id=? AND status='rejected'",(job,))]
    budget=RuntimeService(h.db.conn).budget();calls=h.db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    packet=topic_core.action_packet(h.db.conn,"core_draft")
    atoms=packet["review_packet"]["artifact"]["atoms"]
    kept=next(atom for atom in atoms if atom["atom_id"]==identity)
    assert kept["extraction_scope"]["partial_source_receipt"]["rejected"]==1
    assert all(item["evidence_id"] not in {atom["atom_id"] for atom in atoms} for item in rejected)
    assert topic_core.projection(h.db.conn)["stage"]=="core_selection"
    assert topic_core.records(h.db.conn,kind="core_draft")==[]
    assert dict(h.db.fetchone("SELECT * FROM jobs WHERE job_id=?",(job,)))==original_job
    assert [dict(x) for x in h.db.fetchall("SELECT * FROM evidence WHERE job_id=? AND status='rejected'",(job,))]==rejected
    assert liability_rows(h.db.conn,call)==history
    assert h.db.fetchone("SELECT COUNT(*) n FROM calls")["n"]==calls and RuntimeService(h.db.conn).budget()==budget


@pytest.mark.parametrize("defect",["missing_receipt","membership","job_error","unfinished","failed","changed_quote","review_hash"])
def test_partial_status_alone_never_makes_an_atom_readable(selected_round,defect):
    h=selected_round;job,call,identity=partial_source(h)
    if defect=="missing_receipt":h.db.execute("UPDATE evidence SET call_id=NULL WHERE evidence_id=?",(identity,))
    elif defect=="membership":
        result=json.loads(h.db.fetchone("SELECT result FROM jobs WHERE job_id=?",(job,))["result"])
        result["evidence_ids"]=[]
        h.db.execute("UPDATE jobs SET result=? WHERE job_id=?",(json.dumps(result),job))
    elif defect=="job_error":h.db.execute("UPDATE jobs SET error='unresolved failure' WHERE job_id=?",(job,))
    elif defect=="unfinished":h.db.execute("UPDATE jobs SET finished_at=NULL WHERE job_id=?",(job,))
    elif defect=="failed":h.db.execute("UPDATE jobs SET status='failed' WHERE job_id=?",(job,))
    elif defect=="changed_quote":h.db.execute("UPDATE evidence SET quote='A changed quotation' WHERE evidence_id=?",(identity,))
    else:h.db.execute("UPDATE reviews SET target_sha256='stale' WHERE target_id=?",(identity,))
    h.db.conn.commit()
    view=topic_core.projection(h.db.conn)
    assert view["stage"]=="source_reading"
    assert any(item.get("evidence_id")==identity and item["reason"]=="source_extraction_receipt_unverified" for item in view["pending_sources"])


def test_necessary_paper_section_offer_is_not_lost_behind_its_candidate_identity(monkeypatch):
    view={"topic_core":{"pending_sources":[{"candidate_id":"selected-hit","paper_id":"selected-paper"}]}}
    offer=SimpleNamespace(enabled=True,action="admit_evidence",
        parameters={"source":"sections","paper_id":"selected-paper","section_ids":["selected-section"]})
    monkeypatch.setattr("edara.framework.policy.offers.offers_from_view",lambda _: [offer])
    assert required_source_work_available(view)
    offer.parameters={"source":"sections","paper_id":"unrelated-paper","section_ids":["other"]}
    assert not required_source_work_available(view)
    view["topic_core"]["pending_sources"]=[{"candidate_id":"input-document:original-sha","paper_id":"selected-paper"}]
    offer.parameters={"source":"uploads","document_sha256":"original-sha"}
    assert required_source_work_available(view)


def test_noncore_historical_waits_remain_visible_but_do_not_request_resources():
    historical={"source_ref":"old-noncore","blocking":True,"requested_url":"https://example.org/old.pdf"}
    view={"topic_core":{"pending_sources":[{"candidate_id":"current-core","paper_id":"core-paper"}]},
        "literature_hits":[{"hit_id":"current-core","url":"https://example.org/core.pdf"}],
        "source_access_waits":[historical]}
    before=deepcopy(view)
    assert required_source_waits(view)==[]
    assert view==before
    actual={"source_ref":"current-core","blocking":True,"requested_url":"https://example.org/core.pdf"}
    view["source_access_waits"].append(actual)
    assert required_source_waits(view)==[actual]
    # Existing source-local URL equivalence remains authoritative for access.
    actual["source_ref"]="same-url-alias"
    assert required_source_waits(view)==[actual]
