"""Policy/author consumers use R2 corrections; independent review is unchanged."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.authoring import author_payload, validate_author_payload
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import offer_to_decision, offers_from_view
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_authoring import HistoricalV1Client, _method, _setup
from tests.framework.test_policy_offers import author_selection, view
from tests.framework.test_research_versions import research


def _send(monkeypatch, initial, corrected):
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        correction = packet.get("protocol") in {"output-correction/v1", "output-correction/v2"}
        sent.append({"packet": packet, "correction": correction})
        return _raw(prepared, content=json.dumps(corrected if correction else initial), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    return sent


def test_policy_corrects_the_frozen_offer_task_and_replays_without_rebuy(research, monkeypatch):
    db, _, _ = research
    observation = view(research)
    offers = offers_from_view(observation)
    good = author_selection(observation, offers).model_dump(mode="json")
    malformed = deepcopy(good)
    malformed["research_task"]["motivation"]["rq_refs"] = ["missing-rq"]
    sent = _send(monkeypatch, malformed, good)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    policy = PolicyModel(client)
    with execution_scope(db, kind="policy-fixture", budget_microusd=200_000,
                         config={"profile": _profile().model_dump(mode="json")}):
        _job(db, "policy-original")
        selected = policy.select([offer.model_dump(mode="json") for offer in offers], observation, job_id="policy-original")
        origin = client.last_call_id
        original = OperationService(db.conn).get(origin)
        chosen = next(offer for offer in offers if offer.offer_id == selected.offer_id)
        assert offer_to_decision(chosen, selected).artifact_kind == "idea"
        assert selected.model_dump(mode="json") == good
        assert client.last_output_receipt["origin_operation_id"] == origin
        assert client.last_output_receipt["scientific_content_equal"] is False
        assert policy.select([offer.model_dump(mode="json") for offer in offers], observation,
                             job_id="policy-original") == selected
        assert client.last_call_id == origin
        assert OperationService(db.conn).get(origin)["raw"] == original["raw"]
        changed = deepcopy(observation)
        changed["problems"] = []
        with pytest.raises(FrameworkError) as changed_input:
            policy.select([offer.model_dump(mode="json") for offer in offers], changed, job_id="policy-original")
        assert changed_input.value.code == 'operation_identity_conflict'
    assert [item["correction"] for item in sent] == [False, True]
    assert sent[1]["packet"]["locked_fields"] == {"offer_id": good["offer_id"]}
    assert sent[1]["packet"]["original_output"] == malformed
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='policy_audit'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0


def test_organize_reference_registry_fix_recovers_original_paid_selection(research, monkeypatch):
    from dataclasses import replace
    from edara.framework.policy.action_contract import SPECS
    from edara.framework.policy.selection_packet import saved_selection_request
    db, _, _ = research
    observation = view(research)
    observation['topic_core'] = {'round_id': 'round-fixture', 'operations': [
        {'operation': 'paper_selection', 'summary': 'Select relevant sources for this round.'}]}
    current = offers_from_view(observation)
    chosen = next(o for o in current if o.action == 'organize_evidence')
    alias = next(k for k, v in chosen.catalog.items() if v['kind'] == 'problem')
    good = {'offer_id': chosen.offer_id, 'reason': 'Read sources for the declared problem.',
            'research_task': {'purpose': 'Select relevant source material.', 'problem_refs': [alias]}}
    malformed = deepcopy(good)
    malformed['research_task']['problem_refs'] = [chosen.catalog[alias]['id']]
    sent = _send(monkeypatch, malformed, good)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='policy-fixture', budget_microusd=200_000,
                         config={'profile': _profile().model_dump(mode='json')}):
        _job(db, 'organize-original')
        with monkeypatch.context() as historical:
            historical.setitem(SPECS, 'organize_evidence', replace(SPECS['organize_evidence'], references=()))
            from edara.framework.policy import action_contract
            original_fail = action_contract.fail
            def historical_fail(code, message, **details):
                if details.get('field_path') == 'research_task.reference':
                    raise FrameworkError(code, message)
                return original_fail(code, message, **details)
            historical.setattr(action_contract, 'fail', historical_fail)
            old = offers_from_view(observation)
            with pytest.raises(OutputIssue):
                PolicyModel(client).select([o.model_dump(mode='json') for o in old], observation,
                                           job_id='organize-original')
        assert len(sent) == 1
        origin = client.last_call_id
        original = deepcopy(OperationService(db.conn).get(origin))
        processing = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
        request = deepcopy(saved_selection_request(client, 'organize-original'))
        policy = PolicyModel(client)
        selected = policy.select([o.model_dump(mode='json') for o in current], observation,
                                 job_id='organize-original')
        assert selected.model_dump(mode='json') == good
        assert offer_to_decision(chosen, selected).problem_ids == (chosen.catalog[alias]['id'],)
        assert policy.select([o.model_dump(mode='json') for o in current], observation,
                             job_id='organize-original') == selected
        assert saved_selection_request(client, 'organize-original') == request
        after = OperationService(db.conn).get(origin)
        assert after['raw'] == original['raw'] and after['attempts'] == original['attempts']
        saved_processing = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?', (origin,))]
        assert all(item in saved_processing for item in processing)
    assert [item['correction'] for item in sent] == [False, True]
    assert sent[1]['packet']['locked_fields'] == {'offer_id': chosen.offer_id}
    assert sent[1]['packet']['original_output'] == malformed


@pytest.mark.parametrize("fault", ["missing_scientific_field", "outside_evidence"])
def test_author_correction_is_a_new_unpublished_draft_with_packet_validation(research, monkeypatch, fault):
    db, _, _, _, packet = _setup(research)
    good = _method(packet)
    malformed = deepcopy(good)
    if fault == "missing_scientific_field":
        malformed.pop("validation")
    else:
        malformed["required_evidence"] = ["outside-packet"]
    sent = _send(monkeypatch, malformed, good)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind="author-fixture", budget_microusd=200_000,
                         config={"profile": _profile().model_dump(mode="json")}):
        job = start_job(db, kind="policy_author_method", phase="p2", payload={"packet": packet}, action_budget_microusd=100_000)
        with job_scope(db, job):
            actual = author_payload(db, client, packet, job_id=job, kind="method")
            origin = client.last_call_id
            assert actual == validate_author_payload("method", good, packet)
            assert author_payload(db, client, packet, job_id=job, kind="method") == actual
            assert client.last_call_id == origin
    assert [item["correction"] for item in sent] == [False, True]
    assert sent[1]["packet"]["mode"] == "author_draft"
    assert sent[1]["packet"]["original_output"] == malformed
    assert json.loads(sent[1]["packet"]["original_request"]["user"]) == packet
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 0
    assert client.last_output_receipt["requires"] == ["independent_stage_review"]


def test_old_author_contract_keeps_original_bytes_during_bounded_schema_repair(research, monkeypatch):
    db, _, _, _, packet = _setup(research)
    good = _method(packet)
    malformed = {key:value for key,value in good.items() if key != 'validation'}
    sent = []
    async def send(prepared, profile):
        material = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(material)
        value = malformed
        if material.get('mode') == 'schema_repair':
            assert all(spec['field'] == '/validation' for spec in material['repair_specification'])
            value = {'repairs':[{'field':spec['field'], 'operation':spec['operation'], 'value':good['validation']}
                                for spec in material['repair_specification']]}
        return _raw(prepared, content=json.dumps(value), model=profile.model)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = HistoricalV1Client(db, _profile(), budget_microusd=200_000)
    with execution_scope(db, kind='legacy-author-fixture', budget_microusd=200_000,
                         config={'profile':_profile().model_dump(mode='json')}):
        job = start_job(db, kind='policy_author_method', phase='p2', payload={'packet':packet}, action_budget_microusd=100_000)
        with job_scope(db, job):
            assert author_payload(db, client, packet, job_id=job, kind='method') == validate_author_payload('method', good, packet)
            origin = client.last_call_id
            original = deepcopy(OperationService(db.conn).get(origin))
            assert original['request']['output_contract']['version'] == 'structured-output/v1'
            assert not original['request']['output_contract'].get('correction_policy')
            assert author_payload(db, client, packet, job_id=job, kind='method') == validate_author_payload('method', good, packet)
            assert OperationService(db.conn).get(origin)['raw'] == original['raw']
    assert len(sent) == 2 and sent[1]['mode'] == 'schema_repair'
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n'] == 1


def test_fake_selection_also_validates_frozen_task_without_inventing_correction(research):
    observation = view(research)
    offers = offers_from_view(observation)
    selection = author_selection(observation, offers).model_dump(mode="json")
    selection["research_task"]["motivation"]["rq_refs"] = ["wrong-rq"]
    class FakeClient:
        calls = 0
        def complete_json(self, *args, **kwargs):
            self.calls += 1
            return selection
    client = FakeClient()
    with pytest.raises(FrameworkError):
        PolicyModel(client).select([offer.model_dump(mode="json") for offer in offers], observation)
    assert client.calls == 1


@pytest.mark.parametrize('legacy_schema', [False, True])
def test_comparison_problem_alias_repair_keeps_original_offer_and_raw(research, monkeypatch, legacy_schema):
    from edara.framework.policy.offers import OfferSelection
    from tests.framework.test_candidate_comparison import _mandate, candidates
    db, service, _ = research
    _mandate(research)
    candidates(research)
    observation = view(research)
    offers = offers_from_view(observation)
    chosen = next(o for o in offers if o.action == 'compare_candidates' and o.enabled)
    if legacy_schema:
        schema = deepcopy(chosen.task_schema)
        schema['properties']['problem_refs']['items'] = {'type':'string'}
        chosen = chosen.model_copy(update={'task_schema':schema})
        offers = [chosen if o.offer_id == chosen.offer_id else o for o in offers]
    good = {'offer_id':chosen.offer_id, 'reason':'Compare the current scientific alternatives', 'research_task':{
        'purpose':'Compare exact source-bound differences and retain unknown novelty',
        'candidate_refs':[key for key,item in chosen.catalog.items() if item['kind']=='version'
            and item['id'] in chosen.parent_versions], 'problem_refs':[]}}
    malformed = deepcopy(good)
    malformed['research_task']['problem_refs'] = ['unknown-problem-alias']
    sent = _send(monkeypatch, malformed, good)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    policy = PolicyModel(client)
    with execution_scope(db, kind='policy-fixture', budget_microusd=200_000,
                         config={'profile':_profile().model_dump(mode='json')}):
        _job(db, 'compare-problem-reference')
        selected = policy.select([o.model_dump(mode='json') for o in offers], observation,
                                 job_id='compare-problem-reference')
        origin = client.last_call_id
        original = deepcopy(OperationService(db.conn).get(origin))
        assert selected.model_dump(mode='json') == good
        assert offer_to_decision(chosen, selected).action == 'compare_candidates'
        assert policy.select([o.model_dump(mode='json') for o in offers], observation,
                             job_id='compare-problem-reference') == selected
        assert OperationService(db.conn).get(origin)['raw'] == original['raw']
        assert len(sent) == 2
        assert sent[1]['packet']['locked_fields'] == {'offer_id':chosen.offer_id}
        assert sent[1]['packet']['original_output'] == malformed
