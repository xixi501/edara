"""One frozen search contract reaches the model, compiler and actual dispatcher."""
from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import OfferSelection, compile_selection, offers_from_view
from edara.framework.policy.search_contract import limits
from edara.framework.policy.selection_packet import task_schema
from edara.framework.research.fake import FakeStageClient
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from tests.framework.test_policy_offers import view
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_versions import research


class SearchSelection(FakeStageClient):
    def __init__(self, db, queries, max_results):
        super().__init__(db)
        self.queries, self.max_results = queries, max_results

    def response(self, request):
        assert "offers" in request and "references" in request
        offer = next(item for item in request["offers"] if item["action"] == "seek_evidence")
        return {"offer_id": offer["offer_id"], "reason": "Find source material for the declared comparison.",
                "research_task": {
                    "problem_refs": [alias for alias, item in request["references"].items() if item["kind"] == "problem"][:1],
                    "queries": self.queries, "max_results": self.max_results,
                    "expected_information": "Whether the bounded query yields relevant source references.",
                    "approach": "Search each specified contrast without treating metadata as admitted evidence."}}


class RecordedSearch:
    def __init__(self):
        self.requests = []

    def search(self, query, *, max_results):
        self.requests.append((query, max_results))
        return []


@pytest.mark.parametrize("config,expected", [
    ({}, {"max_queries": 8, "max_results_per_query": 20}),
    ({"search_limits": {"max_queries": 4, "max_results_per_query": 7}},
     {"max_queries": 4, "max_results_per_query": 7}),
])
def test_frozen_limits_match_public_schema_compiled_command_and_actual_search(research, config, expected):
    db, _, _ = research
    assert limits(config) == expected
    queries = [f"allocation contrast condition {index}" for index in range(expected["max_queries"])]
    client = SearchSelection(db, queries, expected["max_results_per_query"])
    policy, search = PolicyModel(client), RecordedSearch()
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", scout_search=search)
    result = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, budget_microusd=100_000, config=config).run()
    assert result["status"] == "paused", result
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request["observation"]["search_limits"] == expected
    offered = next(item for item in request["offers"] if item["action"] == "seek_evidence")
    schema = task_schema(request, offered)
    assert schema["properties"]["queries"]["maxItems"] == expected["max_queries"]
    assert schema["properties"]["max_results"]["maximum"] == expected["max_results_per_query"]
    assert len(dispatcher.dispatched) == 1
    assert dispatcher.dispatched[0]["parameters"]["search_limits"] == expected
    assert dispatcher.dispatched[0]["parameters"]["queries"] == queries
    assert search.requests == [(query, expected["max_results_per_query"]) for query in queries]
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='scout_query' AND status='done'")["n"] == len(queries)
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='policy_audit'")["n"] == 0


@pytest.mark.parametrize("config,count", [({}, 10), ({"search_limits": {"max_queries": 4}}, 5)])
def test_oversized_selection_is_rejected_before_audit_or_dispatch_without_truncating_original(research, config, count):
    db, _, _ = research
    queries = [f"preserved original query {index}" for index in range(count)]
    client = SearchSelection(db, queries, 5)
    policy, search = PolicyModel(client), RecordedSearch()
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", scout_search=search)
    result = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, budget_microusd=100_000, config=config).run()
    assert result["status"] == "paused", result
    assert dispatcher.dispatched == [] and search.requests == []
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='policy_audit'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='scout_query'")["n"] == 0
    calls = db.fetchall("SELECT response_json FROM calls WHERE kind='policy_selection' ORDER BY rowid")
    assert calls
    for call in calls:
        assert json.loads(call["response_json"])["research_task"]["queries"] == queries
    step = db.fetchone("SELECT status,decision_json FROM policy_steps WHERE policy_run_id=?", (result["run_id"],))
    assert step["status"] == "isolated"
    assert json.loads(step["decision_json"]) == {}
    failure = json.loads(db.fetchone("SELECT result_json FROM execution_commands WHERE kind='task_failure'")["result_json"])
    assert failure['category'] == 'output_contract' and failure['remaining_model_rounds'] == 1


def test_selection_replans_share_two_round_limit_across_pause_and_restart(research):
    from edara.framework.execution.service import RuntimeService
    db, _, _ = research
    client = SearchSelection(db, ['oversized preserved query'] * 10, 5)
    policy = PolicyModel(client)
    dispatcher = TracingDispatcher(db.path.parent, mode='fake', scout_search=RecordedSearch())
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode='fake', audit_model=policy,
                     max_steps=1, budget_microusd=100_000)
    for index in range(3):
        result = loop.run()
        if index < 2:
            assert result['status'] == 'paused', result
            runtime = RuntimeService(db.conn)
            state = runtime.get_execution(loop.execution_id)
            runtime.control(loop.execution_id, 'resume', expected_control_revision=state['control_revision'],
                            idempotency_key='selection-fixture-resume-' + str(index))
            loop = PolicyLoop(db.path.parent, policy, dispatcher, mode='fake', audit_model=policy,
                max_steps=1, budget_microusd=100_000, config=state['config'], run_id=loop.run_id,
                resume=True, execution_id=loop.execution_id)
    assert result['status'] == 'waiting_engineering'
    failures = [json.loads(r['result_json']) for r in db.fetchall(
        "SELECT result_json FROM execution_commands WHERE kind='task_failure' ORDER BY rowid")]
    assert [f['model_rounds_used'] for f in failures] == [1, 2, 2]
    assert failures[-1]['next_action'] == 'isolate_and_replan'
    assert len(client.requests) == 3 and dispatcher.dispatched == []
    from edara.framework.execution.model_recovery import execution_status
    state = RuntimeService(db.conn).get_execution(loop.execution_id)
    assert execution_status(db.conn, state)['status'] == 'waiting_engineering'


def test_compiler_uses_frozen_offer_limits_and_does_not_accept_a_model_override(research):
    observation = view(research)
    observation['budget'] = {'limit_microusd': 7_000_000, 'available_microusd': 7_000_000}
    observation["search_limits"] = limits({"search_limits": {"max_queries": 4}})
    offer = next(item for item in offers_from_view(observation) if item.action == "seek_evidence")
    problem = next(alias for alias, item in offer.catalog.items() if item["kind"] == "problem")
    task = {"problem_refs": [problem], "queries": [f"query {index}" for index in range(10)], "max_results": 5,
            "expected_information": "Find bounded source references.", "approach": "Read explicit query results."}
    selected = OfferSelection(offer_id=offer.offer_id, reason="Exercise the exact frozen query allowance.", research_task=task)
    with pytest.raises(FrameworkError) as rejected:
        compile_selection(offer, selected)
    assert rejected.value.code == "invalid_policy_selection"
    assert selected.research_task["queries"] == task["queries"] and len(task["queries"]) == 10
    # Limits are program bindings, never model-written scientific parameters.
    task["queries"] = ["one bounded query"]
    task["search_limits"] = {"max_queries": 99, "max_results_per_query": 99}
    with pytest.raises(FrameworkError) as override:
        compile_selection(offer, selected.model_copy(update={"research_task": task}))
    assert override.value.code == "invalid_policy_selection"


@pytest.mark.parametrize('used', [0, 4, 6, 7])
def test_topic_remaining_queries_match_menu_schema_compiler_and_consumer(research, used):
    from edara.framework.policy.research_scope import focused, topic_query_contract, validate_decision_queries
    observation=view(research);scope=focused();observation['research_scope']=scope
    observation['budget'] = {'limit_microusd': 7_000_000, 'available_microusd': 7_000_000}
    observation['core_evidence_budget']={'topic_queries':used,'usage':{},'stage':{'queries':0,'reads':0}}
    offer=next(o for o in offers_from_view(observation) if o.action=='seek_evidence' and o.operation=='search')
    bounds=topic_query_contract(scope,used);remaining=bounds['max_queries']
    assert offer.enabled==(remaining>0)
    assert offer.task_schema['properties']['queries']['maxItems']==remaining
    assert offer.parameters['query_contract']==bounds
    problem=next(alias for alias,item in offer.catalog.items() if item['kind']=='problem')
    task={'problem_refs':[problem],'queries':[f'query {i}' for i in range(max(1,remaining))],'max_results':2,'expected_information':'Find scoped evidence.',
          'approach':'Search the remaining permitted comparisons.'}
    choice=OfferSelection(offer_id=offer.offer_id,reason='Use the original remaining allowance.',research_task=task)
    if remaining:
        compiled=compile_selection(offer,choice)
        validate_decision_queries(compiled,observation)
        changed={**observation,'core_evidence_budget':{**observation['core_evidence_budget'],'topic_queries':scope['max_initial_queries']}}
        with pytest.raises(FrameworkError):validate_decision_queries(compiled,changed)
        task['queries'].append('exceeds the remaining allowance')
        with pytest.raises(FrameworkError):compile_selection(offer,choice.model_copy(update={'research_task':task}))
    else:
        assert 'topic_search_query_limit' in offer.blocking_reasons
        with pytest.raises(FrameworkError):compile_selection(offer,choice)


def test_replaying_original_search_does_not_spend_its_reservation_twice():
    import sqlite3
    from edara.framework.policy.research_scope import topic_query_usage, topic_query_contract, focused
    conn=sqlite3.connect(':memory:');conn.row_factory=sqlite3.Row
    conn.execute('CREATE TABLE jobs(job_id TEXT,parent_job_id TEXT,kind TEXT,payload TEXT,input_bindings_json TEXT)')
    for identity,parent,kind in [('first',None,'policy_seek_evidence'),('nested','first','search'),('second',None,'policy_seek_evidence')]:
        conn.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(identity,parent,kind,'{}','{}'))
    for i in range(6):
        conn.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(f'q{i}','nested' if i<4 else 'second','scout_query','{}','{"round_id":"r1"}'))
    assert topic_query_usage(conn,'r1')==6
    assert topic_query_usage(conn,'r1',action_job_id='first')==2
    assert topic_query_usage(conn,'r1',action_job_id='new-action')==6
    assert topic_query_usage(conn,'other-round')==0
    assert topic_query_contract(focused(),topic_query_usage(conn,'r1',action_job_id='first'))['max_queries']==4
    conn.close()


def test_policy_request_distinguishes_satisfied_search_from_deferred_report_disposition(research):
    # This checks the model-facing interface, not whether a real search is proved.
    observation = view(research)
    observation['budget'] = {'limit_microusd': 7_000_000, 'available_microusd': 7_000_000}
    observation["mandate"]["require_supplementary_search"] = True
    requirement = {"required": True, "search_completed": True, "completed": False,
                   "status": "pending", "blocking_reasons": ["search_disposition_required"],
                   "searches": [], "accepted_dispositions": []}
    observation["run_requirements"] = requirement
    offers = offers_from_view(observation)
    captured = []

    class Capture:
        def complete_json(self, system, user, *, job_id, kind):
            packet = json.loads(user)
            captured.append((system, packet))
            read = next(o for o in packet["offers"] if o["action"] == "inspect" and o["enabled"])
            return {"offer_id": read["offer_id"], "reason": "Read the available material before choosing further research work.",
                    "research_task": {"purpose": "Inspect the selected stored evidence."}}

    selected = PolicyModel(Capture()).select([o.model_dump(mode="json") for o in offers], observation,
                                           job_id="interface-only-fixture")
    assert selected.offer_id in {o.offer_id for o in offers}
    system, packet = captured[0]
    assert packet["observation"]["run_requirements"] == requirement
    assert "When search_completed is true" in system and "execution is already satisfied" in system
    assert "completed=false with search_disposition_required" in system
    assert "not a prerequisite for reading or admitting" in system
    assert "belongs to a conclude Offer's task_schema, not to seek_evidence" in system
    assert "Another search alone cannot close that reporting item" in system
    assert "Further search remains allowed" in system
    search = next(o for o in packet["offers"] if o["action"] == "seek_evidence")
    conclude = next(o for o in packet["offers"] if o["action"] == "conclude" and o["operation"] == "inconclusive")
    assert search["enabled"] and conclude["enabled"]
    assert "search_dispositions" not in task_schema(packet, search)["properties"]
    assert "search_dispositions" in task_schema(packet, conclude)["properties"]
