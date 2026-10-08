from copy import deepcopy
import json
import pytest
from edara.agent.context_wire_policy import READABLE_FIRST, validate_capture
from edara.agent.context_encoding import LITERAL_WIRE, capsule_body
from edara.agent.context_structured_encoding import WIRE_ENCODING as STRUCTURED
from edara.agent.research_memory import MemoryQuery, MemoryResult, build_context_capsule
from edara.agent.research_context import request_token_upper_bound
from edara.agent.store_v2 import StateRef, StateStoreError
from test_context_structured_encoding import material


def capture(prompt, limit, wire):
    result=MemoryResult(MemoryQuery(StateRef('fixture',10,'a'*64),'scientific_reviewer','scope','goal',()),
        'b'*64,(),'lexical_baseline')
    return build_context_capsule(result,instructions='Read every scientific field.',model_identity={'model':'fixture'},
        count_tokens=request_token_upper_bound,tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
        token_limit=limit,request_token_limit=limit,request_prompt=json.dumps(prompt),compact_request=True,
        capture_sources=True,optional_token_target=min(100,limit),wire_encoding=wire)


def test_direct_text_is_preferred_and_compression_only_resolves_actual_overflow():
    prompt=material()['query']
    direct=capture(prompt,100000,READABLE_FIRST)
    compressed=capture(prompt,100000,STRUCTURED)
    assert direct['wire_encoding']==LITERAL_WIRE and direct['query_encoding']=='json'
    assert compressed['token_count']<direct['token_count']
    limit=(direct['token_count']+compressed['token_count'])//2
    bounded=capture(prompt,limit,READABLE_FIRST)
    assert bounded['wire_encoding']==STRUCTURED and bounded['token_count']<=limit
    assert capsule_body(direct)==capsule_body(bounded)
    assert capsule_body(direct)['query']==prompt


def test_literal_remedy_cannot_silently_fall_back_to_structured_text():
    from edara.agent.research_memory import ContextBudgetExceeded
    prompt=dict(inputs=dict(literal_context_repair={},material=material()['query']))
    direct=capture(prompt,100000,LITERAL_WIRE)
    # The same complete document fits the compressed envelope but the remedy
    # must fail instead of repeating that representation under another label.
    from edara.agent.context_encoding import render_wire_body
    body=capsule_body(direct)
    packed,_=render_wire_body(body,encoding=STRUCTURED)
    lower=request_token_upper_bound([direct['messages'][0],dict(role='user',content=packed)])
    assert lower<direct['token_count']
    with pytest.raises(ContextBudgetExceeded,match='literal-context remedy'):
        capture(prompt,(lower+direct['token_count'])//2,READABLE_FIRST)


def test_literal_encoding_requires_its_historical_policy():
    from types import SimpleNamespace
    class View:
        state_ref=SimpleNamespace(sequence=10)
        def references(self,_):return [('new','new')]
        def version_sequence(self,*_):return 9
        def read_blob(self,_):return json.dumps({'wire_encoding':READABLE_FIRST}).encode()
        def continuation_metadata(self,ref):return json.loads(self.read_blob(ref))
        def get(self,*_):return None
    capsule=capture({'material':'complete text'},10000,READABLE_FIRST)
    validate_capture(View(),capsule)
    changed=deepcopy(capsule);changed['state_ref']['sequence']=8
    with pytest.raises(StateStoreError,match='historical encoding binding'):validate_capture(View(),changed)


def test_typed_decisions_keep_their_own_payload_and_source_validation(monkeypatch):
    from edara.agent import decisions
    from edara.agent.store_v2 import digest
    from test_agent_decisions import chunks
    from edara.agent.passage_decisions import payload_for
    payload=payload_for('risk',chunks(1));plan={'purpose':'literature.passage.rank'}
    capsule=dict(schema_version=decisions.CAPSULE_SCHEMA,role=decisions.SERVICE,
        state_ref=StateRef('fixture',10,'a'*64).as_dict(),model_identity=decisions.service_config()['identity'],
        invocation_id='decision-invocation',plan=plan,reservation_bounds={},plan_sha256=digest(plan),
        batch_index=0,payload=payload,token_count=decisions.token_bound(payload))
    capsule['capsule_sha256']=digest(capsule)
    bound=[]
    monkeypatch.setattr(decisions,'validate_bound_context',lambda view,row:bound.append((view,row)))
    view=object()
    validate_capture(view,capsule,invocation_id='decision-invocation')
    assert bound==[(view,capsule)] and 'messages' not in capsule
    with pytest.raises(StateStoreError,match='requested invocation'):
        validate_capture(view,capsule,invocation_id='other')
    malformed=dict(capsule,messages=[])
    with pytest.raises(StateStoreError,match='capsule fields'):
        validate_capture(view,malformed)
    def stale(*args):raise StateStoreError('Stale native Decisions source.')
    monkeypatch.setattr(decisions,'validate_bound_context',stale)
    with pytest.raises(StateStoreError,match='Stale native Decisions source'):
        validate_capture(view,capsule)
