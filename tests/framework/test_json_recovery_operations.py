"""Syntax restoration never purchases another response or grants scientific acceptance."""
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import (
    OperationService, PROCESSOR_VERSION, JSON_RECOVERY_PROCESSOR, JSON_CONTRACT_RECOVERY_PROCESSOR,
    JSON_LITERAL_RECOVERY_PROCESSOR, JSON_COMPOSED_RECOVERY_PROCESSOR,
)
from edara.framework.execution.output import preview_recovery, processed_receipt
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.cli import _parser, _output_recovery
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research


CONTRACT = OutputContract(role="fixture", schema={"type": "object", "properties": {
    "answer": {"type": "string"}, "requirements": {"type": "array", "items": {"type": "object", "properties": {
        "text": {"type": "string"}, "confidence": {"type": "number"}}, "required": ["text", "confidence"]}}},
    "required": ["answer", "requirements"]}, semantic_validator="fixture/v1")
BROKEN = '{"answer":"retain uncertainty","requirements":[{"text":"Do not claim the hypothesis is established.","confidence":0.85]}'


def capture(db, monkeypatch, *, historical=False, content=BROKEN, unknown=False, finish="stop", contract=CONTRACT, round_id=None):
    sent = []
    async def send(prepared, configured):
        sent.append(prepared)
        if unknown:
            raise FrameworkError("outcome_unknown", "No captured provider response")
        raw = _raw(prepared, content=content)
        body = json.loads(base64.b64decode(raw.body_base64))
        body["choices"][0]["finish_reason"] = finish
        return raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(body).encode()).decode()})
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    profile = _profile()
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    result = error = None
    with execution_scope(db, kind="fixture", budget_microusd=100_000,
                         config={"profile": profile.model_dump(mode="json"), **({"round_id":round_id} if round_id else {})}):
        _job(db, "original")
        with monkeypatch.context() as old:
            if historical:
                def refuse(*args, **kwargs):
                    raise FrameworkError("json_recovery_ineligible", "Historical parser had no syntax recovery")
                old.setattr(OperationService, "recover_json", refuse)
            try:
                result = client.complete_json("system", "user", job_id="original", kind="fixture", output_contract=contract)
            except FrameworkError as exc:
                error = exc
    return client.last_call_id, sent, result, error


def test_new_response_keeps_original_failure_and_recovers_without_changing_scientific_fields(db, monkeypatch):
    operation_id, sent, result, error = capture(db, monkeypatch)
    assert error is None
    assert result == {"answer": "retain uncertainty", "requirements": [
        {"text": "Do not claim the hypothesis is established.", "confidence": 0.85}]}
    op = OperationService(db.conn).get(operation_id)
    assert op["original_processing"]["status"] == "invalid" and op["original_processing"]["processor_version"] == PROCESSOR_VERSION
    assert op["processing"]["processor_version"] == JSON_RECOVERY_PROCESSOR
    receipt = processed_receipt(db.conn, operation_id)
    assert receipt["changes"][0]["kind"] == "json_single_closure"
    original = json.loads(base64.b64decode(json.loads(op["raw"]["raw_json"])["body_base64"]))
    assert original["choices"][0]["message"]["content"] == BROKEN
    assert len(sent) == len(op["attempts"]) == 1


@pytest.mark.parametrize('historical',[False,True])
def test_field_header_recovery_keeps_original_values_failure_cost_and_proof(db,monkeypatch,historical):
    value={'answer':'Do not accept the unsupported claim.','requirements':[{'text':'Keep its boundary.','confidence':0.25}]}
    content=json.dumps(value).replace('"answer":', '"answer "bridge":"":')
    op,sent,result,error=capture(db,monkeypatch,content=content,historical=historical)
    before=OperationService(db.conn).get(op);money=RuntimeService(db.conn).budget()
    writes=db.conn.total_changes
    preview=preview_recovery(db.conn,op)
    assert db.conn.total_changes==writes and preview['status']=='ready' and preview['result']==value
    assert preview['metadata']['unconsumed_text'][0]['text'].rstrip()=='"answer "bridge":"":'
    if historical:
        assert isinstance(error,OutputIssue)
        with execution_scope(db,kind='resume-header',budget_microusd=0):
            _job(db,'header-consumer')
            assert LiveModelClient(db,_profile(),budget_microusd=0).resume_operation(op,job_id='header-consumer')==value
    else:
        assert result==value and error is None
    receipt=processed_receipt(db.conn,op)
    assert receipt['result']==value and receipt['changes'][0]['kind']=='json_schema_field_header'
    assert receipt==processed_receipt(db.conn,op)
    after=OperationService(db.conn).get(op)
    for key in ('raw','attempts','request','original_processing'):assert after[key]==before[key]
    assert len(sent)==1 and RuntimeService(db.conn).budget()==money


def test_historical_syntax_then_field_recovery_preview_does_not_write_or_grant_execution(db,monkeypatch):
    from edara.framework.execution import shape_recovery
    contract=CONTRACT.model_copy(update={'role':'topic_core_exploration'})
    value={'answer':'Keep the independent negative finding.',
        'requirements':[{'text':'Keep its boundary.','confidence':'wrong type'}]}
    content=json.dumps(value).replace('"answer":', '"answer "bridge":"":')
    op,sent,_,error=capture(db,monkeypatch,content=content,historical=True,contract=contract)
    assert isinstance(error,OutputIssue)
    before=OperationService(db.conn).get(op);money=RuntimeService(db.conn).budget()
    writes=db.conn.total_changes
    preview=preview_recovery(db.conn,op)
    assert preview['status']=='blocked'
    assert preview['correction']['status']=='available_to_original_consumer'
    assert preview['correction']['repair_fields']==['/requirements/0/confidence']
    assert preview['correction']['model_calls_required']==1
    with pytest.raises(FrameworkError,match='No valid complete response'):
        shape_recovery._origin(db.conn,op)
    assert db.conn.total_changes==writes and OperationService(db.conn).get(op)==before
    assert len(sent)==1 and RuntimeService(db.conn).budget()==money


@pytest.mark.parametrize('historical', [False, True])
def test_complete_fenced_object_preserves_surrounding_prose_and_original_receipt(db, monkeypatch, historical):
    value={'answer':'insufficient','requirements':[{'text':'No independent source supports generalization.','confidence':0.4}]}
    content='Source qualifications follow.\n```json\n'+json.dumps(value)+'\n```\n\nThis is indirect evidence only; do not treat it as an independent replication.'
    operation,sent,result,error=capture(db,monkeypatch,content=content,historical=historical)
    before=OperationService(db.conn).get(operation);money=RuntimeService(db.conn).budget()
    preview=preview_recovery(db.conn,operation)
    assert preview['status']=='ready' and preview['result']==value
    notes=preview['metadata']['unconsumed_text']
    assert notes==[{'position':'before','text':'Source qualifications follow.\n'},
                  {'position':'after','text':'\nThis is indirect evidence only; do not treat it as an independent replication.'}]
    if historical:
        assert isinstance(error,OutputIssue)
        with execution_scope(db,kind='resume-fenced',budget_microusd=0):
            _job(db,'fenced-consumer')
            assert LiveModelClient(db,_profile(),budget_microusd=0).resume_operation(operation,job_id='fenced-consumer')==value
    else:
        assert result==value and error is None
    proof=processed_receipt(db.conn,operation);assert proof['metadata']['unconsumed_text']==notes
    assert processed_receipt(db.conn,operation)==proof
    after=OperationService(db.conn).get(operation)
    for key in ('raw','attempts','original_processing','request'):assert after[key]==before[key]
    assert RuntimeService(db.conn).budget()==money and len(sent)==1


@pytest.mark.parametrize('historical', [False, True])
@pytest.mark.parametrize('prefix', ['', 'This does not establish a general result.\n'])
def test_open_presentation_fence_reuses_complete_json_and_preserves_paid_history(db, monkeypatch, historical, prefix):
    value = {'answer':'insufficient','requirements':[{'text':'Keep the source limits.','confidence':0.4}]}
    content = prefix + '```json\n' + json.dumps(value) + '\n'
    op, sent, result, error = capture(db, monkeypatch, content=content, historical=historical)
    original = OperationService(db.conn).get(op); money = RuntimeService(db.conn).budget()
    writes = db.conn.total_changes
    preview = preview_recovery(db.conn, op)
    assert preview['status'] == 'ready' and preview['result'] == value and db.conn.total_changes == writes
    if historical:
        assert isinstance(error, OutputIssue)
        with execution_scope(db, kind='resume-open-fence', budget_microusd=0):
            _job(db, 'open-fence-consumer')
            assert LiveModelClient(db, _profile(), budget_microusd=0).resume_operation(op, job_id='open-fence-consumer') == value
    else:
        assert error is None and result == value
    proof = processed_receipt(db.conn, op)
    assert proof['changes'][0]['kind'] == 'json_open_fenced_object'
    assert proof['metadata']['unconsumed_text'] == ([{'position':'before','text':prefix}] if prefix else [])
    assert processed_receipt(db.conn, op) == proof
    after = OperationService(db.conn).get(op)
    for key in ('raw', 'request', 'attempts', 'original_processing'):
        assert after[key] == original[key]
    assert len(sent) == 1 and RuntimeService(db.conn).budget() == money


def test_open_fence_never_recovers_a_provider_truncated_response(db, monkeypatch):
    value = {'answer':'insufficient','requirements':[]}
    op, sent, result, error = capture(db, monkeypatch, content='```json\n'+json.dumps(value), finish='length')
    assert result is None and error is not None and len(sent) == 1
    assert preview_recovery(db.conn, op)['status'] == 'blocked'


@pytest.mark.parametrize('content', [
    '```json\n{"answer":"one"}\n```\n```json\n{"answer":"two"}\n```',
    '```json\n{"answer":"one"}\n```\n{"answer":"two"}',
    '```json\n{"answer":"one", "answer":"two"}\n```\nA note.',
    '```json\n{"answer":"one"\n```\nA note.',
    '```json\n{"answer":"one"}\n```\nfalse',
    '```json\n{"answer":"one"',
    '```json\n{"answer":"one"}\n{"answer":"two"}',
    '```json\n{"answer":"one", "answer":"two"}',
    '```json\n{"answer":"one"}\nA trailing judgment.',
    '```json\n{"answer":NaN}',
    '```json\n[{"answer":"one"}]',
    '```python\n{"answer":"one"}',
])
def test_fenced_notes_do_not_choose_between_payloads_or_repair_scientific_values(content):
    from edara.framework.execution.json_syntax import recover_fenced_object
    with pytest.raises(FrameworkError):recover_fenced_object(content)


def test_historical_preview_cli_apply_and_restart_preserve_raw_costs_and_error(db, monkeypatch):
    operation_id, sent, _, error = capture(db, monkeypatch, historical=True)
    assert isinstance(error, OutputIssue)
    service = OperationService(db.conn)
    original = service.get(operation_id)
    money = RuntimeService(db.conn).budget("topic")
    writes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    preview = preview_recovery(db.conn, operation_id)
    assert preview["status"] == "ready" and preview["changes"][0]["char"] == "}"
    assert db.conn.total_changes == writes
    db.conn.execute("PRAGMA query_only=OFF")
    args = _parser().parse_args(["output-recover", "--workspace", str(db.path.parent), "--operation", operation_id,
        "--expected-request-hash", original["request_hash"], "--raw-id", original["raw"]["raw_id"], "--idempotency-key", "recover-one-closure"])
    applied = _output_recovery(args)
    assert applied["status"] == "completed"
    assert _output_recovery(args)["execution_id"] == applied["execution_id"]
    after = service.get(operation_id)
    for key in ("request", "prepared", "raw", "attempts", "original_processing"):
        assert original[key] == after[key]
    assert RuntimeService(db.conn).budget("topic") == money
    with execution_scope(db, kind="consume", budget_microusd=0):
        _job(db, "new-consumer")
        client = LiveModelClient(db, _profile(), budget_microusd=0)
        assert client.resume_operation(operation_id, job_id="new-consumer") == preview["result"]
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 1


def shape_contract(role="fixture"):
    return OutputContract(role=role, schema={"type":"object", "properties":{
        "payload":{"type":"object","properties":{
            "verdict":{"type":"string","enum":["partial","pass"]},
            "reason":{"type":"string"}, "requirements":{"type":"array","items":{"type":"string"}},
            "evidence_refs":{"type":"array","items":{"type":"string","enum":["e1"]}}},
            "required":["verdict","reason","requirements","evidence_refs"]}},"required":["payload"]},
        semantic_validator="fixture/v1")


@pytest.mark.parametrize("role", ["policy_selection", "policy_author_method", "research_reviewer", "research_arbiter", "policy_audit"])
def test_frozen_shape_recovery_preserves_opinions_and_original_ledger_across_restart(db, monkeypatch, role):
    broken='{"payload":{"verdict":"partial","reason":"Keep uncertainty","requirements":["Preserve comparison conditions"],"evidence_refs":["e1"]}'
    operation_id,sent,_,error=capture(db,monkeypatch,historical=True,content=broken,contract=shape_contract(role))
    assert isinstance(error,OutputIssue)
    service=OperationService(db.conn);before=service.get(operation_id);money=RuntimeService(db.conn).budget()
    writes=db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    preview=preview_recovery(db.conn,operation_id)
    assert preview['status']=='ready'
    assert preview['json_processor_version']==JSON_CONTRACT_RECOVERY_PROCESSOR
    assert preview['changes'][0]['rule_version']=='json-contract-closure/v1'
    assert not preview['changes'][0]['value_constraints_used']
    assert preview['result']==json.loads(broken+'}')
    assert db.conn.total_changes==writes
    db.conn.execute('PRAGMA query_only=OFF')
    args=_parser().parse_args(['output-recover','--workspace',str(db.path.parent),'--operation',operation_id,
        '--expected-request-hash',before['request_hash'],'--raw-id',before['raw']['raw_id'],'--idempotency-key','shape-recovery'])
    applied=_output_recovery(args)
    assert applied['status']=='completed'
    assert _output_recovery(args)['execution_id']==applied['execution_id']
    after=service.get(operation_id)
    assert after['processing']['processor_version']==JSON_CONTRACT_RECOVERY_PROCESSOR
    for key in ('request','prepared','raw','attempts','original_processing'):
        assert after[key]==before[key]
    assert RuntimeService(db.conn).budget()==money
    assert processed_receipt(db.conn,operation_id)['result']==preview['result']
    with execution_scope(db,kind='consumer',budget_microusd=0):
        _job(db,'shape-consumer')
        client=LiveModelClient(db,_profile(),budget_microusd=0)
        assert client.resume_operation(operation_id,job_id='shape-consumer')==preview['result']
    assert len(sent)==1


def test_structural_recovery_does_not_fix_invalid_reference_values(db,monkeypatch):
    broken='{"payload":{"verdict":"partial","reason":"Keep uncertainty","requirements":["Keep conditions"],"evidence_refs":["source1"]}'
    op,sent,result,error=capture(db,monkeypatch,content=broken,contract=shape_contract())
    assert isinstance(error,OutputIssue) and result is None
    assert OperationService(db.conn).get(op)['processing']['processor_version']==JSON_CONTRACT_RECOVERY_PROCESSOR
    assert OperationService(db.conn).saved_result(op)['result']['payload']['evidence_refs']==['source1']
    assert preview_recovery(db.conn,op)['status']=='blocked'
    assert len(sent)==1


@pytest.mark.parametrize("content", [
    '{"answer":{"text":"a","label":"b"}',
    '{"answer":"missing value","requirements":[{"text":]}',
])
def test_ambiguous_or_incomplete_scientific_values_are_not_recovered(db, monkeypatch, content):
    operation_id, sent, result, error = capture(db, monkeypatch, content=content)
    assert isinstance(error, OutputIssue) and result is None
    assert preview_recovery(db.conn, operation_id)["status"] == "blocked"
    assert OperationService(db.conn).get(operation_id)["processing"]["status"] == "invalid"
    assert len(sent) == 1


def test_schema_still_rejects_wrong_fields_after_unique_syntax_restoration(db, monkeypatch):
    broken = '{"answer":"retain uncertainty","requirements":[{"text":"keep condition","confidence":0.85,"unknown_scientific_claim":"not allowed"]}'
    operation_id, sent, result, error = capture(db, monkeypatch, content=broken)
    assert isinstance(error, OutputIssue) and error.diagnostics["classification"] == "schema" and result is None
    assert OperationService(db.conn).get(operation_id)["processing"]["status"] == "valid"
    assert preview_recovery(db.conn, operation_id)["status"] == "blocked"
    assert len(sent) == 1


@pytest.mark.parametrize("unknown,finish", [(True, "stop"), (False, "length")])
def test_unknown_or_truncated_output_never_uses_syntax_recovery(db, monkeypatch, unknown, finish):
    operation_id, sent, result, error = capture(db, monkeypatch, unknown=unknown, finish=finish)
    assert error.code == ("outcome_unknown" if unknown else "model_output_truncated") and result is None
    assert preview_recovery(db.conn, operation_id)["status"] == "blocked"
    assert db.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE processor_version=?", (JSON_RECOVERY_PROCESSOR,))["n"] == 0
    assert len(sent) == 1
    if unknown:
        assert RuntimeService(db.conn).budget("topic")["outstanding_hold_microusd"] > 0


def test_restored_policy_choice_still_requires_independent_audit(research, monkeypatch):
    from edara.framework.policy.model import PolicyModel
    from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
    from tests.framework.test_policy_research_loop import TracingDispatcher
    db, _, _ = research
    sent = []
    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        if "offers" in packet:
            sent.append("selection")
            offer = next(o for o in packet["offers"] if o["action"] == "conclude" and o["operation"] == "inconclusive")
            value = {"offer_id": offer["offer_id"], "reason": "Consider ending this bounded fixture study.",
                     "research_task": {"scope": "Only the supplied observation", "unresolved": [{"issue": "A design route remains untested"}],
                         "alternatives": ["Read the independent source"], "reopen_conditions": ["The design route is addressed"]}}
            body = json.dumps(value, separators=(",", ":"))
            body = body.replace('untested"}]', 'untested"]')
        else:
            sent.append("audit")
            body = json.dumps({"verdict": "revise", "reason": "The restored output does not justify ending before evaluating the available design route."})
        return _raw(prepared, content=body)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    profile = _profile()
    policy = PolicyModel(LiveModelClient(db, profile, budget_microusd=100_000))
    audit = PolicyModel(LiveModelClient(db, profile, budget_microusd=100_000, phase="policy_audit"))
    dispatcher = TracingDispatcher(db.path.parent, mode="live")
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="live", execute=True, audit_model=audit,
                      max_steps=1, budget_microusd=100_000, config={"model": profile.model_dump(mode="json")})
    result = loop.run()
    assert result["status"] == "paused" and sent == ["selection", "audit"]
    assert not dispatcher.dispatched
    assert db.fetchone("SELECT status FROM policy_steps")["status"] == "audit_revise"
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0



REDUNDANT = '{"answer":"retain uncertainty","requirements":[{"text":"first limitation","confidence":0.25}},' \
            '{"text":"second limitation","confidence":0.75}}]}'


def test_redundant_closer_recovery_keeps_original_response_cost_and_version(db, monkeypatch):
    from edara.framework.execution.operations import JSON_REDUNDANT_RECOVERY_PROCESSOR
    operation_id,sent,_,error=capture(db,monkeypatch,historical=True,content=REDUNDANT)
    assert isinstance(error,OutputIssue)
    operations=OperationService(db.conn);before=operations.get(operation_id);money=RuntimeService(db.conn).budget()
    writes=db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    preview=preview_recovery(db.conn,operation_id)
    assert preview['status']=='ready' and db.conn.total_changes==writes
    assert preview['json_processor_version']==JSON_REDUNDANT_RECOVERY_PROCESSOR
    assert preview['changes'][0]['kind']=='json_redundant_closures'
    assert preview['changes'][0]['minimal_edit_count']==2
    db.conn.execute('PRAGMA query_only=OFF')
    args=_parser().parse_args(['output-recover','--workspace',str(db.path.parent),'--operation',operation_id,
        '--expected-request-hash',before['request_hash'],'--raw-id',before['raw']['raw_id'],
        '--idempotency-key','redundant-closer-fixture'])
    applied=_output_recovery(args)
    assert applied['status']=='completed' and _output_recovery(args)['execution_id']==applied['execution_id']
    after=operations.get(operation_id)
    assert after['processing']['processor_version']==JSON_REDUNDANT_RECOVERY_PROCESSOR
    assert after['processing']['error_code']=='redundant_closures_interpretation'
    for key in ('request','prepared','raw','attempts','original_processing'):
        assert before[key]==after[key]
    assert RuntimeService(db.conn).budget()==money
    with execution_scope(db,kind='consumer',budget_microusd=0):
        _job(db,'redundant-consumer')
        client=LiveModelClient(db,_profile(),budget_microusd=0)
        assert client.resume_operation(operation_id,job_id='redundant-consumer')==preview['result']
    assert len(sent)==1 and len(after['attempts'])==1


@pytest.mark.parametrize('unknown,finish',[(True,'stop'),(False,'length')])
def test_redundant_closer_rule_never_recovers_unknown_or_truncated_output(db,monkeypatch,unknown,finish):
    from edara.framework.execution.operations import JSON_REDUNDANT_RECOVERY_PROCESSOR
    operation_id,sent,result,error=capture(db,monkeypatch,content=REDUNDANT,unknown=unknown,finish=finish)
    assert result is None and error.code==('outcome_unknown' if unknown else 'model_output_truncated')
    assert preview_recovery(db.conn,operation_id)['status']=='blocked'
    assert not db.fetchone('SELECT 1 FROM execution_processing WHERE processor_version=?',(JSON_REDUNDANT_RECOVERY_PROCESSOR,))
    assert len(sent)==1


def test_saved_single_closure_receipt_never_calls_new_deletion_algorithm(db,monkeypatch):
    operation_id,sent,result,error=capture(db,monkeypatch)
    assert error is None
    from edara.framework.execution import json_syntax
    def forbidden(*args,**kwargs):
        raise AssertionError('A historical v1 receipt must not use the new deletion algorithm')
    monkeypatch.setattr(json_syntax,'recover_redundant_closures',forbidden)
    assert processed_receipt(db.conn,operation_id)['result']==result
    assert len(sent)==1



from tests.framework.test_research_rounds import research as round_research


def test_output_recovery_binds_original_round_and_rejects_historical_round(round_research,monkeypatch):
    from edara.framework.policy import research_rounds
    from tests.framework.test_research_rounds import make_round_request,start_round
    db,service,contract=round_research
    first=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract)))
    operation_id,sent,_,error=capture(db,monkeypatch,historical=True,content=REDUNDANT,round_id=first['round_id'])
    assert error is not None
    original=OperationService(db.conn).get(operation_id)
    budget=RuntimeService(db.conn).budget()
    args=_parser().parse_args(['output-recover','--workspace',str(db.path.parent),'--operation',operation_id,
        '--expected-request-hash',original['request_hash'],'--raw-id',original['raw']['raw_id'],
        '--idempotency-key','current-round-recovery'])
    result=_output_recovery(args)
    assert result['status']=='completed' and result['config']['round_id']==first['round_id']
    assert _output_recovery(args)['execution_id']==result['execution_id']
    assert len(sent)==1 and RuntimeService(db.conn).budget()==budget
    after=OperationService(db.conn).get(operation_id)
    for key in ['request','prepared','raw','attempts','original_processing']:
        assert after[key]==original[key]
    second=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract)),key='next-round')
    assert second['round_id']!=first['round_id']
    before=db.conn.execute('SELECT COUNT(*) FROM execution_state').fetchone()[0]
    args.idempotency_key='must-not-rebind-history-to-current-round'
    with pytest.raises(FrameworkError) as inactive:
        _output_recovery(args)
    assert inactive.value.code=='research_round_inactive'
    assert db.conn.execute('SELECT COUNT(*) FROM execution_state').fetchone()[0]==before
    assert len(sent)==1 and research_rounds.execution_round(db.conn,original['execution_id'])==first['round_id']


@pytest.mark.parametrize('historical', [False, True])
def test_identical_members_recover_locally_and_preserve_original_failure(db, monkeypatch, historical):
    content='```json\n{"answer":"retain uncertainty","answer":"retain uncertainty","requirements":[{"text":"Keep limits","confidence":0.85,"confidence":0.85}]}\n```'
    op,sent,result,error=capture(db,monkeypatch,content=content,historical=historical)
    service=OperationService(db.conn);before=service.get(op);cost=RuntimeService(db.conn).budget()
    if historical:
        assert isinstance(error,OutputIssue)
        with execution_scope(db,kind='consume',budget_microusd=0):
            _job(db,'original-response-consumer')
            result=LiveModelClient(db,_profile(),budget_microusd=0).resume_operation(op,job_id='original-response-consumer')
    else:assert error is None
    assert result=={'answer':'retain uncertainty','requirements':[{'text':'Keep limits','confidence':0.85}]}
    after=service.get(op)
    assert after['processing']['processor_version']=='model-json-identical-members/v1'
    assert after['original_processing']['status']=='invalid'
    for key in ('request','prepared','raw','attempts','original_processing'):assert before[key]==after[key]
    assert RuntimeService(db.conn).budget()==cost and len(sent)==1
    assert processed_receipt(db.conn,op)['changes'][0]['kind']=='json_identical_members'
    assert preview_recovery(db.conn,op)['status']=='ready'


@pytest.mark.parametrize('tail', ['false', '1', 'null', '"true"'])
def test_conflicting_duplicate_member_is_never_selected(db,monkeypatch,tail):
    contract=OutputContract(role='fixture',schema={'type':'object','properties':{'value':{'type':'boolean'}},'required':['value']},semantic_validator='fixture/v1')
    op,sent,result,error=capture(db,monkeypatch,content='{"value":true,"value":'+tail+'}',contract=contract)
    assert isinstance(error,OutputIssue) and result is None
    assert preview_recovery(db.conn,op)['status']=='blocked' and len(sent)==1


def _evidence_assessment_contract():
    item = {
        "additionalProperties": False,
        "allOf": [{
            "if": {"properties": {"verdict": {"enum": ["supports", "contradicts", "mixed"]}},
                   "required": ["verdict"]},
            "then": {"properties": {"evidence_refs": {"minItems": 1}}},
        }],
        "properties": {
            "problem_ref": {"enum": ["p1", "p2"], "type": "string"},
            "verdict": {"enum": ["supports", "contradicts", "mixed", "insufficient"], "type": "string"},
            "evidence_refs": {"items": {"enum": ["e1", "e2"], "type": "string"},
                              "minItems": 0, "type": "array"},
            "reason": {"minLength": 3, "type": "string"},
            "limitations": {"default": [], "items": {"type": "string"}, "type": "array"},
        },
        "required": ["problem_ref", "verdict", "reason"],
        "type": "object",
    }
    schema = {
        "$defs": {"EvidenceAssessmentWireItem": item},
        "additionalProperties": False,
        "properties": {"assessments": {
            "allOf": [
                {"contains": {"additionalProperties": True,
                              "properties": {"problem_ref": {"const": "p1"}},
                              "required": ["problem_ref"], "type": "object"}},
                {"contains": {"additionalProperties": True,
                              "properties": {"problem_ref": {"const": "p2"}},
                              "required": ["problem_ref"], "type": "object"}},
            ],
            "items": {"$ref": "#/$defs/EvidenceAssessmentWireItem"},
            "maxItems": 2, "minItems": 2, "type": "array",
            "unevaluatedProperties": False,
        }},
        "required": ["assessments"],
        "type": "object",
    }
    return OutputContract(role="policy_evidence_assessment", schema=schema,
                          semantic_validator="policy_evidence_assessment/v1")


def test_contract_closure_recovers_fenced_evidence_assessment_missing_two_closers(db, monkeypatch):
    value = {"assessments": [
        {"problem_ref": "p1", "verdict": "mixed", "evidence_refs": ["e1"],
         "reason": "The source supports only a bounded form.", "limitations": []},
        {"problem_ref": "p2", "verdict": "insufficient", "evidence_refs": [],
         "reason": "Only author inference was available for generalization.",
         "limitations": ["e2's saturation point may depend on dataset scale and task"]},
    ]}
    complete = json.dumps(value, ensure_ascii=False)
    content = "```json\n" + complete[:-2] + "\n```"
    contract = _evidence_assessment_contract()
    operation_id, sent, result, error = capture(
        db, monkeypatch, historical=True, content=content, contract=contract
    )
    assert isinstance(error, OutputIssue) and result is None
    before = OperationService(db.conn).get(operation_id)
    writes = db.conn.total_changes
    preview = preview_recovery(db.conn, operation_id)
    assert db.conn.total_changes == writes
    assert preview["status"] == "ready"
    assert preview["json_processor_version"] == JSON_CONTRACT_RECOVERY_PROCESSOR
    assert preview["changes"][0]["rule_version"] == "json-contract-closure/v1"
    assert preview["changes"][0]["chars"] == "]}"
    assert preview["result"] == value
    after = OperationService(db.conn).get(operation_id)
    for key in ("raw", "attempts", "request", "original_processing"):
        assert after[key] == before[key]
    assert len(sent) == 1


@pytest.mark.parametrize("historical", [False, True])
def test_operation_preview_and_recover_literal_syntax_replace(db, monkeypatch, historical):
    content = (
        '```json\n'
        '{"answer": "retain uncertainty", '
        '"requirements": [{"text": "f123-a6e4e124d3".replace("e124d3", "e104d3"), "confidence": 0.85}]}\n'
        '```'
    )
    expected = {
        "answer": "retain uncertainty",
        "requirements": [{"text": "f123-a6e4e104d3", "confidence": 0.85}],
    }
    operation_id, sent, result, error = capture(db, monkeypatch, historical=historical, content=content)
    if historical:
        assert isinstance(error, OutputIssue) and result is None
    else:
        assert error is None and result == expected
    writes = db.conn.total_changes
    preview = preview_recovery(db.conn, operation_id)
    assert db.conn.total_changes == writes
    assert preview["status"] == "ready"
    assert preview["json_processor_version"] == JSON_LITERAL_RECOVERY_PROCESSOR
    assert preview["result"] == expected
    service = OperationService(db.conn)
    with execution_scope(db, kind="recovery", budget_microusd=0, config={}):
        _job(db, "recover-lit")
        service.recover_json(operation_id, job_id="recover-lit")
    replay = service.preview_json_recovery(operation_id)
    assert replay["json_processor_version"] == JSON_LITERAL_RECOVERY_PROCESSOR
    assert replay["existing_processing"] is True
    assert len(sent) == 1


@pytest.mark.parametrize("historical", [False, True])
def test_operation_preview_recovers_composed_redundant_closure_and_identical_duplicates(db, monkeypatch, historical):
    content = (
        '{"answer": "retain uncertainty", "answer": "retain uncertainty", '
        '"requirements": [{"text": "bounded", "confidence": 0.85}]}}}'
    )
    expected = {
        "answer": "retain uncertainty",
        "requirements": [{"text": "bounded", "confidence": 0.85}],
    }
    operation_id, sent, result, error = capture(db, monkeypatch, historical=historical, content=content)
    if historical:
        assert isinstance(error, OutputIssue) and result is None
    else:
        assert error is None and result == expected
    writes = db.conn.total_changes
    preview = preview_recovery(db.conn, operation_id)
    assert db.conn.total_changes == writes
    assert preview["status"] == "ready"
    assert preview["json_processor_version"] == JSON_COMPOSED_RECOVERY_PROCESSOR
    assert preview["result"] == expected
    service = OperationService(db.conn)
    with execution_scope(db, kind="recovery", budget_microusd=0, config={}):
        _job(db, "recover-comp")
        service.recover_json(operation_id, job_id="recover-comp")
    replay = service.preview_json_recovery(operation_id)
    assert replay["json_processor_version"] == JSON_COMPOSED_RECOVERY_PROCESSOR
    assert replay["existing_processing"] is True
    assert len(sent) == 1


def test_operation_preview_still_rejects_conflicting_duplicates_under_redundant_closure(db, monkeypatch):
    content = (
        '{"answer": "retain uncertainty", "answer": "different", '
        '"requirements": [{"text": "bounded", "confidence": 0.85}]}}}'
    )
    operation_id, sent, result, error = capture(db, monkeypatch, historical=True, content=content)
    assert isinstance(error, OutputIssue) and result is None
    preview = preview_recovery(db.conn, operation_id)
    assert preview["status"] == "blocked"
    with pytest.raises(FrameworkError) as err:
        OperationService(db.conn).preview_json_recovery(operation_id)
    assert err.value.code == "json_recovery_ambiguous"
