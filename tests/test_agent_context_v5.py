"""Versioned lossless requests and real journal helper recovery, without network."""
import base64
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.agent.context_encoding import capsule_body, render_wire_body
from edara.agent.research_context import request_token_upper_bound
from edara.agent.research_memory import MemoryQuery, MemoryResult, build_context_capsule, validate_context_capsule
from edara.agent.store_v2 import StateRef, StateStoreError, canonical_bytes, digest


def _capsule(body, **kwargs):
    result = MemoryResult(MemoryQuery(StateRef('fixture', 1, 'a'*64), 'proposer', 'scope', 'goal'),
                          'b'*64, (), 'lexical_baseline')
    return build_context_capsule(result, instructions='Preserve 科学约束.', model_identity={'model':'fixture'},
        count_tokens=request_token_upper_bound, tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
        token_limit=100000, request_token_limit=100000, request_prompt=json.dumps(body),
        compact_request=True, capture_sources=True, **kwargs)


@pytest.mark.parametrize('body', [
    {'unicode':'临床限制与反证😀'*300, 'zero':0, 'boolean':False, 'literal':{'$ref':0}},
    {'a':'重复但不可删除的限制😀'*300, 'b':'重复但不可删除的限制😀'*300},
    {'not_repeated':'No shared strings here.'},
])
def test_versioned_wire_is_lossless_and_selects_smaller_actual_bytes(body):
    old = _capsule(body)
    new = _capsule(body, wire_encoding='utf8-min/v1')
    assert old['schema_version'] == 'edara.agent-context-capsule/v4'
    assert new['schema_version'] == 'edara.agent-context-capsule/v5'
    assert capsule_body(new)['query'] == body
    wire, refs = render_wire_body(capsule_body(new))
    assert wire == new['messages'][1]['content']
    assert (new['query_encoding'] == 'references') == refs
    assert new['token_count'] == request_token_upper_bound(new['messages'])
    assert new['token_count'] <= old['token_count']
    assert _capsule(body) == old  # new algorithm cannot change legacy replay
    tampered = deepcopy(new)
    tampered['query_encoding'] = 'json' if refs else 'references'
    tampered['capsule_sha256'] = digest({k:v for k,v in tampered.items() if k != 'capsule_sha256'})
    with pytest.raises(StateStoreError):
        validate_context_capsule(tampered)


def test_sentence_identity_and_deterministic_offsets_keep_entire_unicode_source():
    from edara.agent.context_helper_v4 import sentences, selected_spans, coverage_verdict
    text = '支持结果。但仅适用于 A；存在😀反证。未决问题仍待验证。'
    piece = dict(text=text, text_sha256=digest(text), start=700, allowance=1000)
    rows = sentences(piece)
    assert len(rows) == 3
    assert ''.join(r['text'] for r in rows) == text
    assert sentences(piece) == rows
    payload = {'sentence_ids':[r['sentence_id'] for r in rows]}
    assert [text[a:b] for a,b in selected_spans(piece,payload)] == [r['text'] for r in rows]
    with pytest.raises(ValueError, match='unique'):
        selected_spans(piece, {'sentence_ids':[rows[0]['sentence_id']]*2})
    with pytest.raises(ValueError, match='IDs'):
        coverage_verdict(dict(constraints_preserved=True,counterevidence_preserved=True,
            boundaries_preserved=True,missing_sentence_ids=['invented']), piece)
    assert not coverage_verdict(dict(constraints_preserved=True,counterevidence_preserved=False,
        boundaries_preserved=True,missing_sentence_ids=[rows[1]['sentence_id']]), piece)


def test_parent_feasibility_stops_impossible_protected_repair_before_helpers(monkeypatch):
    from edara.agent import context_management as cm
    from edara.agent.context_helper_v4 import parent_feasibility
    body = dict(query={'description':'Can summarize. '*100, 'constraints':'Must keep '+('条件😀'*10000)}, required_sources=[])
    monkeypatch.setattr(cm, 'document', lambda _:deepcopy(body))
    plan = dict(system='Keep conditions.', capability_id='proposal.experiment.design', budget={'input_limit':12000})
    result = parent_feasibility(plan)
    assert not result['possible'] and result['lower_bound'] > 12000
    assert body['query']['description'].startswith('Can summarize.')


def _v4_fixture(store, monkeypatch, *, initialize=False, truncated=False, elapsed_ms=100, timed_response=True):
    from test_agent_context_management import _summary_fixture
    from edara.agent import research_context
    from edara.agent.model_transport import TIMED_DELIVERY_SCHEMA
    loop, policy, transport = _summary_fixture(store, initialize=initialize)
    for model in loop.model_ports:
        model.transport.client = SimpleNamespace(timeout=900)
        save = model.transport.journal.save_response
        role = model.role
        def timed(call_id, raw, *, usage, save=save, role=role, bound_transport=model.transport):
            envelope = json.loads(raw)
            if timed_response:
                envelope.update(schema_version=TIMED_DELIVERY_SCHEMA, transfer_elapsed_milliseconds=elapsed_ms)
            if truncated and role == 'scientific_reviewer' and bound_transport.sends == 0:
                response = json.loads(base64.b64decode(envelope['provider_response_base64']))
                response['choices'][0].update(finish_reason='length')
                response['choices'][0]['message']['content'] = ''
                envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(response)).decode()
            return save(call_id, canonical_bytes(envelope), usage=usage)
        monkeypatch.setattr(model.transport.journal, 'save_response', timed)
        if role == 'proposer':
            model.transport.responses = iter([lambda prompt:json.dumps({'sentence_ids':[
                json.loads(prompt)['sentences'][0]['sentence_id']]})]*30)
        else:
            model.transport.responses = iter([json.dumps(dict(constraints_preserved=True,
                counterevidence_preserved=True,boundaries_preserved=True,missing_sentence_ids=[]))]*30)
    original = research_context.build_context_capsule
    def versioned(*args, **kwargs):
        kwargs['wire_encoding'] = 'utf8-min/v1'
        return original(*args, **kwargs)
    monkeypatch.setattr(research_context, 'build_context_capsule', versioned)
    return loop, policy, transport


def test_helper_commits_extraction_before_coverage_and_reuses_saved_response(tmp_path, monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.context_management import pending_plans, management_results
    from edara.agent.model_transport import activity_milliseconds
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CAPSULE_V5_CODEC))
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, proposer = _v4_fixture(store, monkeypatch, initialize=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        _, ref, plan = pending_plans(store.view())[0]
        assert plan['implementation'] == 'context-manager/v4'
        proposer.interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert proposer.sends == 1
        proposer.interrupt = False
        loop.pause(created_at=f.NOW);loop.resume(created_at=f.NOW)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert proposer.sends == 1
        rows = sorted(management_results(store.view(), ref), key=lambda r:r['state_ref']['sequence'])
        assert len(rows) == 1 and rows[0]['step'] == 'extract' and rows[0]['status'] == 'in_progress'
        assert activity_milliseconds(store.view(),rows[0]['call_id']) == rows[0]['elapsed_ms'] == 100
        loop.step(created_at=f.NOW, policy_model=policy)
        assert proposer.sends == 1
        rows = sorted(management_results(store.view(), ref), key=lambda r:r['state_ref']['sequence'])
        assert rows[-1]['step'] == 'coverage' and rows[-1]['excerpt_call_id'] == rows[0]['call_id']
        assert len(list(store.view().references('context_summaries'))) == 1
        assert store.verify()['verdict'] == 'passed'


def test_coverage_at_authorized_ceiling_stops_without_regenerating_excerpt(tmp_path, monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.context_management import pending_plans, management_results
    from edara.agent.model_budget_state import read_model_authorization
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CAPSULE_V5_CODEC))
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, proposer = _v4_fixture(store, monkeypatch, initialize=True, truncated=True)
        reviewer = next(m for m in loop.model_ports if m.role == 'scientific_reviewer')
        reviewer.parameters['max_tokens'] = read_model_authorization(store.view())['roles']['scientific_reviewer']['request_output_token_bound']
        for _ in range(4):
            loop.step(created_at=f.NOW, policy_model=policy)
        _, ref, _ = pending_plans(store.view())[0]
        rows = sorted(management_results(store.view(),ref), key=lambda r:r['state_ref']['sequence'])
        assert [r['step'] for r in rows] == ['extract','coverage','coverage']
        assert rows[-1]['status'] == 'blocked' and rows[-1]['call_id'] is None
        assert proposer.sends == reviewer.transport.sends == 1
        assert not list(store.view().references('context_summaries'))
        assert store.verify()['verdict'] == 'passed'



def test_impossible_large_parent_and_inherited_exhaustion_dispatch_zero_helpers(tmp_path, monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.context_management import pending_plans, management_results
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
    monkeypatch.setattr(f,'CODECS',(*f.CODECS,CAPSULE_V5_CODEC))
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,proposer=_v4_fixture(store,monkeypatch,initialize=True)
        model=loop.model_ports[0]
        protected='Scientific conditions and counterevidence must survive. '*1300
        document={'description':'Compressible explanation. '*500,'inputs':{'frozen_conditions':protected}}
        def frame(_):
            return model.call(system='Respect all scientific conditions.',prompt=json.dumps(document))
        loop.registry.resolve(TOPIC_FRAME_CAPABILITY).proposer.frame=frame
        loop.step(created_at=f.NOW,policy_model=policy)
        _,ref,plan=pending_plans(store.view())[0]
        before=canonical_bytes(plan)
        loop.step(created_at=f.NOW,policy_model=policy)
        rows=management_results(store.view(),ref)
        assert len(rows)==1 and rows[0]['status']=='blocked' and rows[0]['call_id'] is None
        assert proposer.sends==0 and loop.model_ports[1].transport.sends==0
        assert canonical_bytes(store.view().read_object(ref))==before
        from edara.agent.context_helper_v4 import selection
        source=deepcopy(plan)
        source['helper_lineage']={'source_context_ids':['a'*64],'inherited_rounds':3,'inherited_activity_ms':None}
        class View:
            def references(self,name):return []
        selected=selection(View(),ref,source)
        assert 'inherited helper rounds' in selected['block']
        assert store.verify()['verdict']=='passed'


def test_unknown_activity_pauses_after_saved_response_without_zero_time_fallback(tmp_path, monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.context_management import pending_plans,management_results
    monkeypatch.setattr(f,'CODECS',(*f.CODECS,CAPSULE_V5_CODEC))
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,proposer=_v4_fixture(store,monkeypatch,initialize=True,timed_response=False)
        loop.step(created_at=f.NOW,policy_model=policy)
        _,ref,plan=pending_plans(store.view())[0]
        loop.step(created_at=f.NOW,policy_model=policy)
        row=management_results(store.view(),ref)[0]
        assert row['status']=='blocked' and row['failure_kind']=='time'
        assert row['elapsed_ms']==plan['helper_limits']['active_timeout_ms']>0
        assert proposer.sends==1 and loop.model_ports[1].transport.sends==0
        assert store.verify()['verdict']=='passed'


def test_helper_elapsed_budget_accumulates_across_completed_substeps(tmp_path,monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.context_management import pending_plans,management_results
    monkeypatch.setattr(f,'CODECS',(*f.CODECS,CAPSULE_V5_CODEC))
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,proposer=_v4_fixture(store,monkeypatch,initialize=True,elapsed_ms=900000)
        loop.step(created_at=f.NOW,policy_model=policy)
        _,ref,plan=pending_plans(store.view())[0]
        assert plan['helper_limits']['active_timeout_ms']==5400000
        for _ in range(7):loop.step(created_at=f.NOW,policy_model=policy)
        rows=sorted(management_results(store.view(),ref),key=lambda r:r['state_ref']['sequence'])
        assert rows[-1]['status']=='blocked' and rows[-1]['failure_kind']=='time' and rows[-1]['call_id'] is None
        assert sum(r['elapsed_ms'] for r in rows)==5400000
        assert proposer.sends+loop.model_ports[1].transport.sends==6
        assert store.verify()['verdict']=='passed'


def test_truncated_coverage_grows_only_failed_step_within_authorization(tmp_path,monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.context_management import pending_plans,management_results
    original=f.initialize_task
    def authorize(store,root):
        auth=json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['scientific_reviewer']['request_output_token_bound']=80
        root['budget_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_bytes(auth)).as_dict()
        original(store,root)
    monkeypatch.setattr(f,'initialize_task',authorize)
    monkeypatch.setattr(f,'CODECS',(*f.CODECS,CAPSULE_V5_CODEC))
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,proposer=_v4_fixture(store,monkeypatch,initialize=True,truncated=True)
        for _ in range(4):loop.step(created_at=f.NOW,policy_model=policy)
        _,ref,_=pending_plans(store.view())[0]
        rows=sorted(management_results(store.view(),ref),key=lambda r:r['state_ref']['sequence'])
        assert [r['step'] for r in rows]==['extract','coverage','coverage']
        assert rows[1]['failure_kind']=='truncated' and rows[2]['status']=='in_progress'
        assert proposer.sends==1 and loop.model_ports[1].transport.sends==2
        requests=[store.view().read_object(ObjectRef.parse(store.view().get('model_calls',r['call_id'])['request_ref'])) for r in rows[1:]]
        assert [r['parameters']['max_tokens'] for r in requests]==[20,40]
        assert requests[0]['messages']==requests[1]['messages']
        assert requests[1]['parameter_adjustment']['source_call_id']==rows[1]['call_id']
        assert store.verify()['verdict']=='passed'



def test_all_helper_parts_complete_and_reopen_resumes_original_scientific_call(tmp_path,monkeypatch):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.context_management import pending_plans,pieces
    from test_agent_output_feedback import SCOPE
    from edara.agent.execution_state import read_skill_executions
    monkeypatch.setattr(f,'CODECS',(*f.CODECS,CAPSULE_V5_CODEC))
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,proposer=_v4_fixture(store,monkeypatch,initialize=True)
        loop.step(created_at=f.NOW,policy_model=policy)
        _,ref,plan=pending_plans(store.view())[0]
        count=len(pieces(plan))
        loop.step(created_at=f.NOW,policy_model=policy)
        assert proposer.sends==1
    with f.open_store(tmp_path) as store:
        loop,policy,proposer=_v4_fixture(store,monkeypatch)
        proposer.responses=iter([lambda prompt:json.dumps({'sentence_ids':[
            json.loads(prompt)['sentences'][0]['sentence_id']]})]*(count-1)+[json.dumps(SCOPE)])
        for _ in range(2*count):loop.step(created_at=f.NOW,policy_model=policy)
        assert not pending_plans(store.view())
        assert proposer.sends==count  # prior committed extraction is never requested again
        executions=read_skill_executions(store.view())
        assert len(executions)==1 and executions[0]['skill_result']['status']=='completed'
        assert store.verify()['verdict']=='passed'


@pytest.mark.parametrize('known', [True, False])
def test_saved_response_is_consumed_after_activity_exhaustion_or_unknown(tmp_path,monkeypatch,known):
    import control_fixture as f
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.context_management import pending_plans,management_results
    monkeypatch.setattr(f,'CODECS',(*f.CODECS,CAPSULE_V5_CODEC))
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,proposer=_v4_fixture(store,monkeypatch,initialize=True,
            timed_response=known,elapsed_ms=5400000)
        loop.step(created_at=f.NOW,policy_model=policy)
        _,ref,plan=pending_plans(store.view())[0]
        proposer.interrupt=True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW,policy_model=policy)
        assert proposer.sends==1
        proposer.interrupt=False
        loop.pause(created_at=f.NOW);loop.resume(created_at=f.NOW)
        loop.step(created_at=f.NOW,policy_model=policy)
        rows=sorted(management_results(store.view(),ref),key=lambda r:r['state_ref']['sequence'])
        assert len(rows)==1 and rows[0]['call_id'] is not None
        assert store.view().get('model_calls',rows[0]['call_id'])['phase']=='committed'
        assert rows[0]['elapsed_ms']==plan['helper_limits']['active_timeout_ms']
        assert proposer.sends==1 and loop.model_ports[1].transport.sends==0
        if known:
            assert rows[0]['status']=='in_progress'
            loop.step(created_at=f.NOW,policy_model=policy)
            rows=sorted(management_results(store.view(),ref),key=lambda r:r['state_ref']['sequence'])
            assert rows[-1]['status']=='blocked' and rows[-1]['call_id'] is None
        else:
            assert rows[0]['status']=='blocked' and rows[0]['failure_kind']=='time'
        assert store.verify()['verdict']=='passed'
