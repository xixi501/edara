from __future__ import annotations

import base64
import json
import pytest
from edara.agent.call_journal import CallOutcomeUnknown, ModelCallJournal
from edara.agent.model_transport import JournalModelTransport
from edara.agent.store_v2 import StateStoreError, digest
from edara.llm.budget import LLMBudgetLedger
from edara.llm.client import LLMClient
from edara.errors import LLMError
from test_agent_call_journal import capsule
from test_agent_task_state import create as create_empty, payload, CODECS, VALIDATORS
from edara.agent.task_state import initialize_task, CAPSULE_SCHEMA
from edara.agent.store_v2 import ObjectRef, AgentStateStoreV2
from edara.agent.contracts import canonical_json_bytes
from edara.llm.budget import policy_sha256
from budget_fixture import _policy, BASE_URL, MODEL

IDENTITY = {"adapter_id": "fake-model", "model_id": MODEL, "provider_endpoint_id": "offline"}


PARAMETERS = {"max_tokens": 20, "temperature": 0, "json_mode": True, "request_options": {}, "response_format_json": True}


def create(path, *, topic_skill=False, config=None):
    if topic_skill:
        from edara.agent.research_execution_state import RESEARCH_EXECUTION_CODECS, validate_research_execution_transition

        store = AgentStateStoreV2.create(path, codecs=(*CODECS, *RESEARCH_EXECUTION_CODECS),
            validators=VALIDATORS | {"research_execution": validate_research_execution_transition},
            source_manifest={"fixture": "native topic Skill transport"})
    else:
        store = create_empty(path)
    root = payload(store, allow_models=True)
    if config is not None:
        root['config_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
    authorization = json.loads(store.read_blob(ObjectRef.parse(root["budget_capsule"])))
    authorization["billing_policy_sha256"] = policy_sha256(_policy())
    authorization["roles"]["proposer"].update(identity=IDENTITY, base_url=BASE_URL, billing_mode="priced")
    if topic_skill:
        from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY

        root["allowed_capabilities"] = sorted(["agent.plan.extend", TOPIC_FRAME_CAPABILITY])
        root["permission_ceiling"].update(filesystem_read=True, filesystem_write=True)
        root["hard_budget"]["max_input_tokens"] = 20000
        authorization["roles"]["proposer"].update(max_input_tokens=20000, request_input_token_bound=10000)
    root["budget_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(authorization)).as_dict()
    root["hard_budget"]["max_cost_microusd"] = _policy()["max_cost_microusd"]
    initialize_task(store, root)
    return store


def reopen(path):
    return AgentStateStoreV2.open(path, codecs=CODECS, validators=VALIDATORS, writable=True)


@pytest.fixture(autouse=True)
def clear_budget():
    LLMClient.clear_budget()
    yield
    LLMClient.clear_budget()


def prepare(store):
    context = capsule(store)
    context["model_identity"] = IDENTITY
    context["capsule_sha256"] = digest({k: v for k, v in context.items() if k != "capsule_sha256"})
    return ModelCallJournal(store).prepare("raw-response", context, parameters=PARAMETERS), context


def response_bytes(*, model=MODEL):
    return json.dumps({"model": model, "choices": [{"message": {"content": '{"answer": "fixture"}'}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}, indent=3).encode()


def fake_http(monkeypatch, raw, requests):
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return raw
    def urlopen(request, timeout):
        requests.append(json.loads(request.data))
        return Response()
    monkeypatch.setattr("urllib.request.urlopen", urlopen)


def transport(store, ledger):
    LLMClient.configure_budget(ledger)
    return JournalModelTransport(ModelCallJournal(store), client=LLMClient(
        BASE_URL, "fake-key", MODEL, max_retries=0), identity=IDENTITY, ledger=ledger)


def test_original_response_and_exact_messages_survive_reopen_without_resend(tmp_path, monkeypatch):
    raw, requests = response_bytes(), []
    fake_http(monkeypatch, raw, requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
    with create(tmp_path) as store:
        call, context = prepare(store)
        runner = transport(store, ledger)
        text, usage = runner.obtain(call)
        assert json.loads(text) == {"answer": "fixture"} and usage["total_tokens"] == 7
        assert requests[0]["messages"] == context["messages"]
        saved, _ = runner.journal.saved_response(call)
        assert base64.b64decode(json.loads(saved)["provider_response_base64"]) == raw
    with reopen(tmp_path) as store:
        assert transport(store, ledger).obtain(call) == (text, usage)
        assert len(requests) == 1 and len(ledger.receipt()["attempts"]) == 1
        assert store.verify()["verdict"] == "passed"


def test_frozen_config_accepts_monotonic_ledger_extension(tmp_path, monkeypatch):
    policy = _policy()
    ledger = LLMBudgetLedger(policy, tmp_path / "billing.json")
    target = {**policy, "max_cost_microusd": policy["max_cost_microusd"] * 2}
    receipt = json.loads((tmp_path / "billing.json").read_text())
    receipt["policy"] = target
    receipt["policy_sha256"] = policy_sha256(target)
    (tmp_path / "billing.json").write_text(json.dumps(receipt), encoding="utf-8")
    raw, requests = response_bytes(), []
    fake_http(monkeypatch, raw, requests)
    with create(tmp_path, config={"billing_policy": policy}) as store:
        call, _ = prepare(store)
        text, _ = transport(store, ledger).obtain(call)
        assert json.loads(text) == {"answer": "fixture"}
        assert len(requests) == 1


@pytest.mark.parametrize('failure', ['incomplete', 'timeout', 'open', 'short_length'])
def test_interrupted_transfer_preserves_partial_and_remains_uncertain(tmp_path, monkeypatch, failure):
    import hashlib
    import http.client
    from email.message import Message
    requests = []
    prefix, tail = b'\n{"choices":', b'[{'

    class Response:
        status = 200
        length = 9 if failure == 'short_length' else None
        headers = Message()
        headers['Content-Type'] = 'application/json'
        headers['X-Request-ID'] = 'fixture-request'
        headers['Set-Cookie'] = 'must-not-be-recorded'
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read1(self, size):
            if not getattr(self, 'started', False):
                self.started = True
                return prefix
            if failure == 'timeout': raise TimeoutError('do-not-log-exception-content')
            if failure == 'short_length': return b''
            raise http.client.IncompleteRead(tail, 42)

    def urlopen(request, timeout):
        requests.append(request)
        if failure == 'open': raise TimeoutError('do-not-log-exception-content')
        return Response()
    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    ledger = LLMBudgetLedger(_policy(), tmp_path / 'billing.json')
    with create(tmp_path) as store:
        call, _ = prepare(store)
        with pytest.raises(LLMError): transport(store, ledger).obtain(call)
        record = ModelCallJournal(store).record(call)
        assert record['phase'] == 'dispatched' and record['response_ref'] is None
        path = tmp_path / 'control' / 'model_transfers' / (call + '.json')
        raw = path.read_text()
        diagnostic = json.loads(raw)
        expected = b'' if failure == 'open' else prefix + (tail if failure == 'incomplete' else b'')
        assert base64.b64decode(diagnostic['partial_response_base64']) == expected
        assert diagnostic['received_sha256'] == hashlib.sha256(expected).hexdigest()
        assert diagnostic['request_ref'] == record['request_ref']
        assert diagnostic['phase'] == ('open' if failure == 'open' else 'body')
        assert diagnostic['status'] == 'interrupted'
        assert diagnostic['errors'][0]['type'] == ('TimeoutError' if failure in {'timeout','open'} else 'IncompleteRead')
        assert 'must-not-be-recorded' not in raw and 'do-not-log-exception-content' not in raw
        assert ledger.receipt()['attempts'][0]['status'] == 'billing_uncertain'
    with reopen(tmp_path) as store:
        with pytest.raises(CallOutcomeUnknown): transport(store, ledger).obtain(call)
        assert len(requests) == 1 and len(ledger.receipt()['attempts']) == 1
        assert path.read_text() == raw
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('status', [403, 429, 503])
def test_http_error_body_bound_to_native_call_with_external_ledger(tmp_path, monkeypatch, status):
    import hashlib
    import io
    import urllib.error
    from email.message import Message
    raw = b'{"error":{"code":"1302","message":"fixture limit"}}'
    requests = []
    def urlopen(request, timeout):
        requests.append(request)
        raise urllib.error.HTTPError(request.full_url, status, 'rejected', Message(), io.BytesIO(raw))
    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
    binding = create_usd_campaign(tmp_path / 'shared-campaign', policy=_policy(), scope_limits_microusd={})
    with create(tmp_path / 'run', config={'campaign': binding, 'billing_policy': _policy()}) as store, \
            CampaignLedger(binding, scope_id=store.head().run_id) as ledger:
        call, _ = prepare(store)
        with pytest.raises(LLMError):
            transport(store, ledger).obtain(call)
        record = ModelCallJournal(store).record(call)
        error = json.loads((store.run_dir / 'control' / 'provider_errors' / (call + '.json')).read_text())
        assert error['request_ref'] == record['request_ref']
        assert base64.b64decode(error['response_body_sample_base64']) == raw
        diagnostic = error['diagnostics'][0]
        assert diagnostic['response_body_sample_sha256'] == hashlib.sha256(raw).hexdigest()
        assert diagnostic['http_status'] == status
        assert diagnostic['call_id'] == ledger.receipt()['attempts'][0]['reservation_id']
        assert record['phase'] == 'dispatched' and record['response_ref'] is None
        with pytest.raises(CallOutcomeUnknown):
            transport(store, ledger).obtain(call)
        assert len(requests) == 1
        assert ledger.receipt()['attempts'][0]['status'] == 'billing_uncertain'
        assert store.verify()['verdict'] == 'passed'


def test_chunked_transfer_keepalive_and_complete_response_are_saved_exactly(tmp_path, monkeypatch):
    import http.client
    import io
    class Sock:
        def makefile(self, *args):
            body = b'\n\n' + response_bytes()
            chunks = [body[:2], body[2:]]
            return io.BytesIO(b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n' +
                b''.join(('%x\r\n' % len(c)).encode()+c+b'\r\n' for c in chunks) + b'0\r\n\r\n')
    def urlopen(request, timeout):
        response = http.client.HTTPResponse(Sock()); response.begin(); return response
    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    ledger = LLMBudgetLedger(_policy(), tmp_path / 'billing.json')
    with create(tmp_path) as store:
        call, _ = prepare(store)
        text, _ = transport(store, ledger).obtain(call)
        assert json.loads(text) == {'answer':'fixture'}
        saved, _ = ModelCallJournal(store).saved_response(call)
        assert base64.b64decode(json.loads(saved)['provider_response_base64']) == b'\n\n' + response_bytes()
        diagnostic = json.loads((tmp_path/'control'/'model_transfers'/(call+'.json')).read_text())
        assert diagnostic['status'] == 'complete' and diagnostic['partial_response_base64'] is None


def test_complete_sse_response_preserves_transport_and_reuses_normalized_result(tmp_path, monkeypatch):
    chunks = [
        {"model": MODEL, "choices": [{"index": 0, "finish_reason": None,
          "delta": {"role": "assistant", "reasoning_content": "check "}}]},
        {"model": MODEL, "choices": [{"index": 0, "finish_reason": None,
          "delta": {"content": '{"answer":'}}]},
        {"model": MODEL, "choices": [{"index": 0, "finish_reason": "stop",
          "delta": {"content": '"fixture"}'}}],
          "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}},
    ]
    raw = b"".join(b"data: " + json.dumps(item).encode() + b"\n\n" for item in chunks) + b"data: [DONE]\n\n"
    requests = []
    fake_http(monkeypatch, raw, requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
    parameters = {**PARAMETERS, "request_options": {"stream": True}}
    with create(tmp_path) as store:
        context = capsule(store)
        context["model_identity"] = IDENTITY
        context["capsule_sha256"] = digest({k: v for k, v in context.items() if k != "capsule_sha256"})
        call = ModelCallJournal(store).prepare("stream-response", context, parameters=parameters)
        LLMClient.configure_budget(ledger)
        runner = JournalModelTransport(ModelCallJournal(store), client=LLMClient(
            BASE_URL, "fake-key", MODEL, max_retries=0, request_options={"stream": True}),
            identity=IDENTITY, ledger=ledger)
        text, usage = runner.obtain(call)
        assert json.loads(text) == {"answer": "fixture"}
        assert usage == {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}
        assert requests[0]["stream"] is True
        saved, _ = runner.journal.saved_response(call)
        envelope = json.loads(saved)
        assert envelope["schema_version"] == "edara.agent-provider-delivery/v2"
        assert base64.b64decode(envelope["provider_transport_base64"]) == raw
        normalized = json.loads(base64.b64decode(envelope["provider_response_base64"]))
        assert normalized["choices"][0]["message"]["reasoning_content"] == "check "
        assert runner.obtain(call) == (text, usage)
        assert len(requests) == 1


@pytest.mark.parametrize('content', ['', '{"answer":"partial"}'])
def test_truncated_response_is_retained_charged_and_not_retried(tmp_path, monkeypatch, content):
    from edara.agent.model_transport import ProviderOutputTruncated
    response=json.loads(response_bytes())
    response['choices'][0].update(finish_reason='length',message={'content':content})
    raw=json.dumps(response).encode();requests=[]
    fake_http(monkeypatch,raw,requests)
    ledger=LLMBudgetLedger(_policy(),tmp_path/'billing.json')
    with create(tmp_path) as store:
        call,_=prepare(store)
        with pytest.raises(ProviderOutputTruncated,match='incomplete'):
            transport(store,ledger).obtain(call)
        assert ModelCallJournal(store).record(call)['phase']=='received'
        assert ledger.receipt()['attempts'][0]['status']=='completed'
        assert base64.b64decode(json.loads(ModelCallJournal(store).saved_response(call)[0])['provider_response_base64'])==raw
    with reopen(tmp_path) as store:
        with pytest.raises(ProviderOutputTruncated):
            transport(store,ledger).obtain(call)
        assert len(requests)==1 and len(ledger.receipt()['attempts'])==1
        assert store.verify()['verdict']=='passed'


def test_response_capture_precedes_billing_and_recovers_same_reservation(tmp_path, monkeypatch):
    raw, requests = response_bytes(), []
    fake_http(monkeypatch, raw, requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
    reconcile = ledger.reconcile
    with create(tmp_path) as store:
        call, _ = prepare(store)
        runner = transport(store, ledger)
        def interrupt(*args, **kwargs):
            assert runner.journal.record(call)["phase"] == "received"
            raise RuntimeError("fixture interruption before settlement")
        monkeypatch.setattr(ledger, "reconcile", interrupt)
        with pytest.raises(RuntimeError, match="before settlement"):
            runner.obtain(call)
        assert ledger.receipt()["attempts"][0]["status"] == "reserved"
    monkeypatch.setattr(ledger, "reconcile", reconcile)
    with reopen(tmp_path) as store:
        assert transport(store, ledger).obtain(call)[1]["total_tokens"] == 7
        assert ledger.receipt()["attempts"][0]["status"] == "completed"
        assert len(requests) == 1


def test_saved_priced_response_settles_after_new_process_restart(tmp_path, monkeypatch):
    import subprocess
    import sys
    from pathlib import Path
    from edara.llm.budget import BudgetReservation, LLMBudgetError
    requests = []
    fake_http(monkeypatch, response_bytes(), requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / 'billing.json')
    with create(tmp_path) as store:
        call, _ = prepare(store)
        runner = transport(store, ledger)
        monkeypatch.setattr(ledger, 'reconcile', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('saved before settlement')))
        with pytest.raises(RuntimeError, match='saved before settlement'):
            runner.obtain(call)
    assert len(requests) == 1
    code = '''
import sys,json,urllib.request
from pathlib import Path
from test_agent_model_transport import reopen,transport,_policy,LLMBudgetLedger
def forbidden(*a,**k): raise AssertionError('Recovery must not call the provider again.')
urllib.request.urlopen=forbidden
root=Path(sys.argv[1]);ledger=LLMBudgetLedger(_policy(),root/'billing.json')
assert ledger.receipt()['attempts'][0]['status']=='billing_uncertain'
with reopen(root) as store:
    text,usage=transport(store,ledger).obtain(sys.argv[2])
    assert usage['total_tokens']==7
    assert transport(store,ledger).obtain(sys.argv[2])==(text,usage)
print(json.dumps(ledger.receipt()))
'''
    result = subprocess.run([sys.executable, '-c', code, str(tmp_path), call],
        cwd=Path(__file__).parent, capture_output=True, text=True)
    assert result.returncode == 0, (result.stdout,result.stderr)
    receipt=json.loads(result.stdout)
    assert len(receipt['attempts'])==1
    assert receipt['attempts'][0]['status']=='completed'
    assert receipt['totals']['charged_cost_microusd']==9
    # Unconfirmed requests cannot be cancelled after a restart to free money.
    ledger=LLMBudgetLedger(_policy(),tmp_path/'unknown-billing.json')
    reservation=ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=100,output_token_limit=20)
    ledger=LLMBudgetLedger(_policy(),tmp_path/'unknown-billing.json')
    with pytest.raises(LLMBudgetError):
        ledger.cancel(reservation,'not_a_confirmed_cancellation')
    before=ledger.receipt()['totals']['charged_cost_microusd']
    with pytest.raises(LLMBudgetError,match='usage'):
        ledger.reconcile(reservation,response_model=MODEL,prompt_tokens=0,completion_tokens=0,total_tokens=0)
    assert ledger.receipt()['totals']['charged_cost_microusd']==before


@pytest.mark.parametrize("raw", [b"not provider JSON", response_bytes(model="another-model")])
def test_invalid_provider_reply_remains_saved_and_is_never_resent(tmp_path, monkeypatch, raw):
    requests = []
    fake_http(monkeypatch, raw, requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
    with create(tmp_path) as store:
        call, _ = prepare(store)
        runner = transport(store, ledger)
        with pytest.raises((LLMError, StateStoreError)):
            runner.obtain(call)
        assert runner.journal.record(call)["phase"] == "received"
        with pytest.raises(StateStoreError):
            runner.obtain(call)
        assert len(requests) == 1
        saved, _ = runner.journal.saved_response(call)
        assert base64.b64decode(json.loads(saved)["provider_response_base64"]) == raw


def test_unknown_dispatch_and_client_drift_do_not_send(tmp_path, monkeypatch):
    requests = []
    fake_http(monkeypatch, response_bytes(), requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / "billing.json")
    with create(tmp_path) as store:
        call, _ = prepare(store)
        runner = transport(store, ledger)
        runner.client.base_url = "https://other.test/v1"
        with pytest.raises(StateStoreError, match="authorization|drifted"):
            runner.obtain(call)
        runner.client.base_url = BASE_URL
        runner.journal.dispatch(call)
        with pytest.raises(CallOutcomeUnknown):
            runner.obtain(call)
        assert requests == [] and ledger.receipt()["attempts"] == []


@pytest.mark.parametrize('temporary_alias',[False,True])
def test_topic_skill_uses_native_json_port_and_reuses_saved_response(tmp_path, monkeypatch,temporary_alias):
    from edara.agent.execution_state import prepare_skill, read_skill_executions
    from edara.agent.research_execution_state import prepare_research_execution_batch
    from edara.agent.plan_state import prepare_plan_updates, read_plan
    from edara.agent.store_v2 import StateUpdate
    from edara.agent.model_transport import NativeResearchJSONModel
    from edara.agent.research_model_ports import DeepSeekEvidenceProposer
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel
    from edara.agent.research_evidence_skills import TopicFrameV2Skill
    from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
    from edara.agent.research_memory import ResearchMemoryIndex, MemoryQuery, build_context_capsule
    from edara.agent.skill_contracts import build_skill_invocation
    from edara.agent.store_v2 import CommitBatch
    from edara.agent.task_state import read_task_root
    from test_agent_task_state import plan_updates, NOW

    config = None
    ledger_type = LLMBudgetLedger
    if temporary_alias:
        import sys
        from edara.llm.budget import RESPONSE_MODEL_EXCEPTION
        price=_policy()
        price['pricing'][0].update(base_url='https://api.deepseek.com',model='deepseek-v4-flash',
            response_model_aliases=['deepseek-v4-flash'])
        module=sys.modules[__name__]
        monkeypatch.setattr(module,'BASE_URL','https://api.deepseek.com')
        monkeypatch.setattr(module,'MODEL','deepseek-v4-flash')
        monkeypatch.setattr(module,'IDENTITY',dict(IDENTITY,model_id='deepseek-v4-flash',provider_endpoint_id='deepseek-official'))
        monkeypatch.setattr(module,'_policy',lambda:price)
        config=dict(response_model_exception=RESPONSE_MODEL_EXCEPTION)
        class AuthorizedLedger(LLMBudgetLedger):
            def reserve(self,**kwargs):
                return super().reserve(**kwargs,response_model_exception=RESPONSE_MODEL_EXCEPTION)
        ledger_type=AuthorizedLedger

    fields = {"objects": ["iterative model"], "tasks": ["error correction"], "methods": ["bounded correction"],
              "mechanisms": ["contraction"], "constraints": ["fixed weights"], "unknowns": ["failure boundary"],
              "include": ["source evidence"], "exclude": ["training changes"]}
    response = json.loads(response_bytes(model='deepseek-flash' if temporary_alias else MODEL))
    response["choices"][0]["message"]["content"] = json.dumps(fields)
    requests = []
    fake_http(monkeypatch, json.dumps(response).encode(), requests)
    ledger = ledger_type(_policy(), tmp_path / "billing.json")

    def context_factory(view, *, role, system, prompt, identity):
        index = ResearchMemoryIndex(view, role=role, research_scope="fixture", encoder=None, mode="lexical_baseline")
        try:
            result = index.query(MemoryQuery(view.state_ref, role, "fixture", prompt))
        finally:
            index.close()
        return build_context_capsule(result, instructions=system, model_identity=identity,
            count_tokens=lambda messages: sum(len(item["content"]) for item in messages),
            tokenizer_identity={"fixture": "character-count"})

    with create(tmp_path, topic_skill=True,config=config) as store:
        root = read_task_root(store.view())
        inputs = [ObjectRef.parse(item) for item in root["initial_input_capsules"]]
        workspace = ResearchWorkspaceV2(store, input_refs=inputs)
        previews = []
        class PreviewingModel(NativeResearchJSONModel):
            def call(self, **kwargs):
                before = (store.head(), ledger.receipt(), self._ordinal)
                preview = self.preview_call(**kwargs)
                assert (store.head(), ledger.receipt(), self._ordinal) == before
                previews.append(preview)
                return super().call(**kwargs)
        model = PreviewingModel(transport(store, ledger), role="proposer",
                                context_factory=context_factory, parameters=PARAMETERS)
        skill = TopicFrameV2Skill(workspace, DeepSeekEvidenceProposer(model))
        capability = skill.skill_spec["capability_id"]
        store.commit(store.head(), CommitBatch(plan_updates(store, root, capability=capability)))
        prepared_inputs = ResearchEvidenceAgentKernel().prepare_native_invocation(
            view=store.view(), capability_id=capability, plan_node_id="node-0").inputs
        invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id="node-0", inputs=prepared_inputs, granted_permissions=skill.skill_spec["required_permissions"], created_at=NOW)
        prepared_ref = prepare_skill(store, skill_spec=skill.skill_spec, invocation=invocation)
        model.bind_execution(invocation["invocation_id"])
        result = skill.execute(invocation)
        if temporary_alias:
            assert model.last_receipt['response_model']=='deepseek-flash'
            assert model.last_receipt['configured_model']=='deepseek-v4-flash'
            assert model.last_receipt['pricing_source'].startswith('user-authorized-estimate:')
            from types import SimpleNamespace
            from edara.agent.proposal_skills import _ProposalSkill
            proposal=object.__new__(_ProposalSkill)
            proposal._bound_model_port=SimpleNamespace(identity=IDENTITY,model=model)
            proposal._bound_model_role='proposer'
            proposal._bound_model_identity=IDENTITY
            assert proposal._validated_model_receipt(model.last_receipt)==model.last_receipt
        assert result["status"] == "completed" and result["evidence_status"] == "not_assessed"
        assert result["usage"]["model_calls"] == 1
        assert workspace.read_json(result["outputs"]["scope_sha256"])["objects"] == fields["objects"]
        saved_call = model.call_ids[0]
        assert ModelCallJournal(store).record(saved_call)["phase"] == "received"
        saved_request = store.read_object(ObjectRef.parse(ModelCallJournal(store).record(saved_call)['request_ref']))
        assert previews[0]['mode'] == 'new' and previews[0]['parameters'] == saved_request['parameters']
        assert previews[0]['context'] == store.read_object(ObjectRef.parse(saved_request['context_ref']))
        assert requests[0]['messages'] == previews[0]['context']['messages']
        assert previews[0]['request_sha256'] == model.last_receipt['request_sha256']
        output_refs = tuple(store.object_ref(sha) for sha in result["output_artifact_sha256"])
        reduction_head = store.head()
        reduction = ResearchEvidenceAgentKernel().reduce_native_execution(
            view=store.view(staged_refs=output_refs), invocation_id=invocation["invocation_id"],
            result=result, output_refs=output_refs)
        assert reduction.continuations == () and store.head() == reduction_head
        with pytest.raises(StateStoreError, match="fixed read scope"):
            ResearchEvidenceAgentKernel().reduce_native_execution(view=store.view(),
                invocation_id=invocation["invocation_id"], result=result, output_refs=output_refs)
        model.bind_execution(invocation["invocation_id"])
        original_call = model.call
        def repaired_consumer(**kwargs):
            kwargs['system'] += '\nConsumer implementation changed after delivery.'
            return original_call(**kwargs)
        monkeypatch.setattr(model, 'call', repaired_consumer)
        assert skill.execute(invocation) == result
        assert model.call_ids == [saved_call] and len(requests) == 1
        assert previews[1]['mode'] == 'saved'
        assert previews[1]['context_sha256'] == previews[0]['context_sha256']
        assert previews[1]['request_sha256'] == previews[0]['request_sha256']
        assert previews[1]['parameters'] == previews[0]['parameters']
        plan = read_plan(store.view())
        plan["nodes"][0]["state"] = "verified"
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id=plan["plan_id"],
                                       nodes=plan["nodes"], created_at=NOW)
        batch = prepare_research_execution_batch(store, prepared_ref=prepared_ref, result=result,
            updates=(*updates, *(StateUpdate("research_artifacts", sha, store.object_ref(sha))
                                 for sha in result["output_artifact_sha256"])))
        with pytest.raises(StateStoreError, match="exactly its own model calls"):
            store.commit(store.head(), batch)
        assert ModelCallJournal(store).record(saved_call)["phase"] == "received"
        ModelCallJournal(store).commit_science(saved_call, batch.updates, audit_refs=batch.audit_refs,
                                              expected_head=store.head())
        assert read_skill_executions(store.view())[0]["skill_result"] == result
        assert ModelCallJournal(store).record(saved_call)["phase"] == "committed"
        assert read_plan(store.view())["nodes"][0]["state"] == "verified"
        assert len(store.view().references("action_attempts")) == 1
        assert store.verify()["verdict"] == "passed"
        assert not (tmp_path / "control/agent/v1").exists()


@pytest.mark.parametrize('content', ['', '   \n'])
def test_empty_response_is_retained_charged_and_not_retried(tmp_path, monkeypatch, content):
    from edara.agent.model_transport import ProviderOutputEmpty
    response=json.loads(response_bytes())
    response['choices'][0].update(finish_reason='stop',message={'content':content})
    raw=json.dumps(response).encode();requests=[]
    fake_http(monkeypatch,raw,requests)
    ledger=LLMBudgetLedger(_policy(),tmp_path/'billing.json')
    with create(tmp_path) as store:
        call,_=prepare(store)
        with pytest.raises(ProviderOutputEmpty):transport(store,ledger).obtain(call)
        assert ModelCallJournal(store).record(call)['phase']=='received'
        assert ledger.receipt()['attempts'][0]['status']=='completed'
        assert base64.b64decode(json.loads(ModelCallJournal(store).saved_response(call)[0])['provider_response_base64'])==raw
    with reopen(tmp_path) as store:
        with pytest.raises(ProviderOutputEmpty):transport(store,ledger).obtain(call)
        assert len(requests)==1 and len(ledger.receipt()['attempts'])==1
        assert store.verify()['verdict']=='passed'


def test_explicit_response_alias_survives_journal_reopen_without_resend(tmp_path,monkeypatch):
    import sys
    from edara.llm.budget import RESPONSE_MODEL_EXCEPTION,validate_budget_receipt
    from edara.agent.campaign_budget import CampaignLedger,campaign_policy
    from test_agent_campaign_budget import campaign
    from edara.agent.model_transport import read_provider_delivery
    from edara.agent.task_state import read_task_root
    binding=dict(campaign(tmp_path/'campaign'),bucket='research')
    price=campaign_policy(json.loads((tmp_path/'campaign/campaign.json').read_bytes()),'research')
    module=sys.modules[__name__]
    identity=dict(adapter_id='official-test',model_id='deepseek-v4-flash',provider_endpoint_id='deepseek-official')
    monkeypatch.setattr(module,'IDENTITY',identity)
    monkeypatch.setattr(module,'MODEL',identity['model_id'])
    monkeypatch.setattr(module,'BASE_URL','https://api.deepseek.com')
    monkeypatch.setattr(module,'_policy',lambda:price)
    raw,requests=response_bytes(model='deepseek-flash'),[]
    fake_http(monkeypatch,raw,requests)
    config=dict(campaign=binding,response_model_exception=RESPONSE_MODEL_EXCEPTION)
    with create(tmp_path/'run',config=config) as store:
        run_id=store.head().run_id
        with CampaignLedger(binding,scope_id=run_id,response_model_exception=RESPONSE_MODEL_EXCEPTION) as ledger:
            call,_=prepare(store)
            runner=transport(store,ledger)
            text,usage=runner.obtain(call)
            assert json.loads(text)=={'answer':'fixture'}
            saved,_=runner.journal.saved_response(call)
            delivered,_=read_provider_delivery(saved,model_id=identity['model_id'],usage=usage,view=store.view())
            assert delivered['model']=='deepseek-flash'
            with pytest.raises(StateStoreError,match='model identity'):
                read_provider_delivery(saved,model_id=identity['model_id'],usage=usage)
            before=ledger.receipt()
            validate_budget_receipt(before)
            assert before['attempts'][0]['status']=='estimated'
            store.verify()
    with reopen(tmp_path/'run') as store:
        with CampaignLedger(binding,scope_id=run_id,response_model_exception=RESPONSE_MODEL_EXCEPTION) as ledger:
            assert transport(store,ledger).obtain(call)==(text,usage)
            assert ledger.receipt()==before
            store.verify()
    assert len(requests)==1
    assert requests[0]['model']=='deepseek-v4-flash'


def test_provider_model_names_preserve_case_without_relaxing_endpoint_ids():
    from edara.agent.kernel_contracts import _model_identity
    from edara.agent.model_transport import read_provider_delivery, DELIVERY_SCHEMA
    from edara.errors import ArtifactValidationError
    identity = dict(IDENTITY, model_id='GLM-5.3-flash')
    assert _model_identity(identity, 'reviewer') == identity
    with pytest.raises(ArtifactValidationError):
        _model_identity(dict(identity, provider_endpoint_id='AUTODL'), 'reviewer')
    raw = response_bytes(model='GLM-5.3-flash')
    saved = json.dumps(dict(schema_version=DELIVERY_SCHEMA, budget_attempt=None,
        provider_response_base64=base64.b64encode(raw).decode())).encode()
    usage = dict(input_tokens=5, output_tokens=2, total_tokens=7)
    assert read_provider_delivery(saved, model_id='GLM-5.3-flash', usage=usage)[0]['model'] == 'GLM-5.3-flash'
    with pytest.raises(StateStoreError, match='identity'):
        read_provider_delivery(saved, model_id='glm-5.3-flash', usage=usage)


@pytest.mark.parametrize('binding', ['allowed', 'old_schema', 'missing_alias', 'wrong_endpoint', 'wrong_requested_model'])
@pytest.mark.parametrize('profile', ['v2', 'conditioned'])
def test_response_alias_requires_frozen_endpoint_and_model_binding(tmp_path, monkeypatch, binding, profile):
    import copy
    from edara.agent.model_transport import read_provider_delivery, NativeResearchJSONModel
    policy = _policy()
    policy['pricing'][0]['response_model_aliases'].append('Model-A')
    config = dict(schema_version='edara.api-research-config/v2', billing_policy=copy.deepcopy(policy),
                  roles={'proposer':dict(identity=IDENTITY, base_url=BASE_URL)})
    if profile == 'conditioned':
        from test_condition_aware_runtime import CONFIG
        config.update(schema_version='edara.api-research-config/v1', condition_aware_proposal=CONFIG)
    if binding == 'old_schema':
        config['schema_version'] = 'edara.api-research-config/v1'
        config.pop('condition_aware_proposal', None)
    if binding == 'missing_alias': config['billing_policy']['pricing'][0]['response_model_aliases'] = [MODEL]
    if binding == 'wrong_endpoint': config['roles']['proposer']['base_url'] = 'https://different.test'
    if binding == 'wrong_requested_model': config['roles']['proposer']['identity'] = dict(IDENTITY,model_id='other')
    raw = response_bytes(model='Model-A')
    usage = dict(input_tokens=5,output_tokens=2,total_tokens=7)
    attempt = dict(base_url=BASE_URL,model=MODEL)
    saved = json.dumps(dict(schema_version='edara.agent-provider-delivery/v1',
        provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=attempt)).encode()
    with create(tmp_path,config=config) as store:
        runner = transport(store,LLMBudgetLedger(_policy(),tmp_path/'billing.json'))
        native = NativeResearchJSONModel(runner,role='proposer',context_factory=None,parameters=PARAMETERS)
        assert native.accepts_response_model('Model-A') is (binding == 'allowed')
        assert not native.accepts_response_model('unrelated')
        if binding == 'allowed':
            response, _ = read_provider_delivery(saved,model_id=MODEL,usage=usage,view=store.view())
            assert response['model'] == 'Model-A'
        else:
            with pytest.raises(StateStoreError,match='model identity'):
                read_provider_delivery(saved,model_id=MODEL,usage=usage,view=store.view())


@pytest.mark.parametrize('profile', ['v2', 'conditioned'])
def test_explicit_alias_response_reopens_without_call_or_fee_duplication(tmp_path,monkeypatch,profile):
    import sys
    policy = _policy()
    policy['pricing'][0]['response_model_aliases'].append('Model-A')
    monkeypatch.setattr(sys.modules[__name__], '_policy', lambda: policy)
    config = dict(schema_version='edara.api-research-config/v2',billing_policy=policy,
                  roles={'proposer':dict(identity=IDENTITY,base_url=BASE_URL)})
    if profile == 'conditioned':
        from test_condition_aware_runtime import CONFIG
        config.update(schema_version='edara.api-research-config/v1', condition_aware_proposal=CONFIG)
    ledger = LLMBudgetLedger(policy,tmp_path/'billing.json')
    requests=[]
    fake_http(monkeypatch,response_bytes(model='Model-A'),requests)
    with create(tmp_path,config=config) as store:
        call,_ = prepare(store)
        result=transport(store,ledger).obtain(call)
        receipt=ledger.receipt()
        assert receipt['attempts'][0]['response_model']=='Model-A'
    with reopen(tmp_path) as store:
        assert transport(store,ledger).obtain(call)==result
        assert ledger.receipt()==receipt
        assert len(requests)==1 and requests[0]['model']==MODEL
        assert store.verify()['verdict']=='passed'
