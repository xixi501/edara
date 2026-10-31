"""Actual independent work may proceed; a blocked scientific slot is never resampled."""
from __future__ import annotations

import hashlib
import json
import httpx

from edara.framework.execution.output import pending_outputs
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import independent_output_work, offers_from_view
from edara.framework.policy.research_observation import snapshot
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_authoring import _setup
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_versions import research
from tests.framework.test_research_versions import promotion
from tests.framework.test_research_recovery import _live_suite
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import run_bundle


TEXT = ("An independently collected source reports that the allocation procedure preserves a fixed reserve "
        "under the specified demand conditions. This observation is bounded to those conditions and is "
        "not evidence that any untested procedure performs better.")


def test_blocked_author_allows_one_real_independent_source_then_waits_without_more_policy_audit(research, monkeypatch):
    def unexpected_http(*args, **kwargs):
        raise AssertionError("No HTTP transport is allowed outside the explicit model fixture")

    monkeypatch.setattr(httpx.Client, "send", unexpected_http)
    monkeypatch.setattr(httpx.AsyncClient, "send", unexpected_http)
    db, _, _ = research
    # Complete the seed fixture before R1 freezes its evidence and review packet.
    with db.transaction() as conn:
        conn.execute("UPDATE sections SET atomized=1 WHERE section_id='s'")
    db, scientific, author, _, _ = _setup(research)
    profile = _profile()
    author = LiveModelClient(db, profile, budget_microusd=200_000, phase='p2')
    monkeypatch.setenv(profile.credential_env, "offline-independent-work-fixture")
    stamp = now()
    source = db.path.parent / "independent-source.txt"
    source.write_text(TEXT, encoding="utf-8")
    digest = hashlib.sha256(TEXT.encode()).hexdigest()
    # The existing research fixture already contains extracted e1/e2. Its seed
    # section is complete; the separate source below has no extracted evidence.
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("independent-source", "Independent bounded observation", str(source), digest, str(source), "live", "parsed", stamp))
        conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("independent-section", "independent-source", 1, "Independent source content", TEXT, digest, 1, stamp))
    selected = scientific.current_selection()["version_id"]
    original_versions = db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"]
    assert all(e["paper_id"] != "independent-source" for e in scientific.get_version(selected)["evidence"])
    sends, choices, blocked_receipt = [], [], {}

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        if "packet" in packet and packet.get("role") == "reviewer":
            sends.append("research_reviewer")
            output = FakeStageClient(db).response(packet)
        elif "offers" in packet:
            enabled = [offer for offer in packet["offers"] if offer["enabled"]]
            methods = [offer for offer in enabled if offer["action"] == "author_artifact" and offer["artifact_kind"] == "method"]
            sources = [offer for offer in enabled if offer["action"] == "admit_evidence" and offer["operation"] == "read_sections"]
            problems = [alias for alias, value in packet["references"].items() if value["kind"] == "problem"]
            evidence = [alias for alias, value in packet["references"].items() if value["kind"] == "evidence"]
            if methods:
                offer = methods[0]
                task = {"problem_refs": problems, "evidence_refs": evidence,
                        "change": "Specify the prospective comparison for this qualified Idea.",
                        "expected_information": "Make the comparison and falsifier explicit before independent method review.",
                        "approach": "Derive the method from the supplied qualified parent and bounded evidence."}
            elif sources:
                offer = next(item for item in sources if "Independent source content" in item["summary"])
                assert packet['observation'].get('task_failures'), "The source must run after the original author is isolated"
                call = db.fetchone("SELECT * FROM calls WHERE kind='policy_author_method'")
                blocked_receipt.update(call=dict(call), raw=[dict(r) for r in db.fetchall(
                    "SELECT * FROM execution_raw_responses WHERE operation_id=?", (call["call_id"],))])
                questions = {value["label"] for value in packet["references"].values() if value["kind"] == "rq"}
                topic_problems = [alias for alias, value in packet["references"].items()
                                  if value["kind"] == "problem" and value["label"] in questions]
                task = {"problem_refs": topic_problems,
                        "purpose": "Extract the independent source while the original Method output awaits contract handling."}
            else:
                raise AssertionError("No concrete independent action exists; Policy must not purchase another decision")
            choices.append(offer)
            sends.append("policy_selection")
            output = {"offer_id": offer["offer_id"], "reason": task.get("purpose", task.get("change")), "research_task": task}
        elif packet.get('protocol', '').startswith('output-correction/'):
            sends.append('output_correction')
            # Exhaust the shared field-correction budget without manufacturing
            # the missing scientific specification or resampling the author.
            output = packet.get('previous_output') or packet.get('original_output') or {}
        elif "reference_rules" in packet:
            sends.append("policy_audit")
            output = {"verdict": "approve", "risk": "low", "reason": "The exact action preserves the blocked original work and grants no scientific qualification.",
                      "prerequisites": [], "output_requirements": [], "carried_limits": [],
                      "progress_assessments": [], "required_changes": []}
        elif "upstream" in packet:
            sends.append("policy_author_method")
            assert packet["upstream"][0]["version_id"] == selected
            # Missing scientific sections cannot be invented by a format repair.
            output = {"title": "Prospective method awaiting a complete scientific specification"}
        elif packet.get("section_text") == TEXT:
            sends.append("atomize")
            output = {"atoms": [{"claim": "The specified procedure retains a fixed reserve under the stated conditions.",
                "mechanism": "Retain the declared fixed reserve.", "effect": "Reserve capacity is retained.",
                "quote": TEXT, "conditions": ["Only the source's declared conditions"],
                "limitations": ["No performance claim about untested procedures"]}], "statements": []}
        else:
            raise AssertionError(("Unexpected external request", sorted(packet)))
        return _raw(prepared, content=json.dumps(output))

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    # A live source makes R1 require live receipts. Obtain three actual journaled
    # fixture responses rather than treating the earlier fake approval as live.
    with execution_scope(db, kind="review", budget_microusd=500_000,
                         config={"fixture_model_config": profile.model_dump(mode="json")}):
        reviewers = _live_suite(db)
        policy = scientific.review_policy(selected, reviewers=[r.descriptor() for r in reviewers])
        bundle = scientific.prepare_review({"version_id": selected, "expected_head": selected,
            "expected_topic_contract_version": scientific.current_contract()["version_id"],
            "idempotency_key": "live-fixture-review", "mode": "live", "budget_microusd": 500_000,
            "execution_context": {"source": "test", "actor": "independent-fixture-review"}}, policy)
        assert run_bundle(db, bundle["bundle_id"], reviewers)["status"] == "pass"
        scientific.promote(promotion(scientific, scientific.get_version(selected), key="live-fixture-selection"))
    assert scientific.eligibility(selected)["qualification"] == "eligible"
    reviews_before = db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"]
    model = PolicyModel(LiveModelClient(db, profile, budget_microusd=500_000, phase="policy"))
    auditor = PolicyModel(LiveModelClient(db, profile, budget_microusd=500_000, phase="policy_audit"))
    dispatcher = TracingDispatcher(db.path.parent, mode="live", p2_clients={"method": author},
                                  admission_model_config=profile.model_dump(mode="json"))
    loop = PolicyLoop(db.path.parent, model, dispatcher, mode="live", audit_model=auditor,
        max_steps=2, budget_microusd=500_000, config={"fixture_model_config": profile.model_dump(mode="json")})
    result = loop.run()
    # The fixture supplies two concrete tasks, then explicitly pauses. Further
    # source searches and candidate revision are legitimate new work, while the
    # exhausted original Method must remain isolated rather than resampled.
    assert result["status"] == "paused", result
    assert [(item["action"], item.get("artifact_kind")) for item in dispatcher.dispatched] == [
        ("author_artifact", "method"), ("admit_evidence", None)]
    assert [item["operation"] for item in choices] == ["create", "read_sections"]
    assert sends.count("policy_selection") == sends.count("policy_audit") == 2
    assert sends.count("policy_author_method") == sends.count("atomize") == 1
    assert sends.count('output_correction') == 2
    assert db.fetchone("SELECT atomized FROM sections WHERE section_id='independent-section'")["atomized"] == 1
    admitted = db.fetchall("SELECT * FROM evidence WHERE paper_id='independent-source'")
    assert len(admitted) == 1 and admitted[0]["status"] == "admitted"
    assert admitted[0]["review_status"] == "accepted_with_limits"
    assert admitted[0]["call_id"] and admitted[0]["quote"] == TEXT
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == original_versions
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == reviews_before
    assert sends.count("research_reviewer") == 3
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0
    author_call = dict(db.fetchone("SELECT * FROM calls WHERE kind='policy_author_method'"))
    assert author_call == blocked_receipt["call"]
    assert [dict(r) for r in db.fetchall("SELECT * FROM execution_raw_responses WHERE operation_id=?",
                                       (author_call["call_id"],))] == blocked_receipt["raw"]
    assert db.fetchone("SELECT status FROM jobs WHERE job_id=?", (author_call["job_id"],))["status"] == "blocked"
    steps = db.fetchall("SELECT status,result_json FROM policy_steps WHERE policy_run_id=? ORDER BY step", (loop.run_id,))
    assert [step["status"] for step in steps] == ["isolated", "done"]
    view = snapshot(db.conn)
    assert not view['output_pending'] and view['task_failures'] and independent_output_work(view)
    assert not any(o.enabled and o.action == 'author_artifact' and o.artifact_kind == 'method'
                   for o in offers_from_view(view))
    assert any(o.enabled and o.action == 'author_artifact' and o.artifact_kind == 'idea'
               for o in offers_from_view(view))
    assert any(offer.enabled and offer.action == "seek_evidence" for offer in offers_from_view(view))
    runtime = RuntimeService(db.conn)
    state = runtime.get_execution(loop.execution_id)
    assert state["status"] == "paused"
    assert view['task_failures'][0]['remaining_model_rounds'] == 0
    assert sends.count("policy_selection") == sends.count("policy_audit") == 2
