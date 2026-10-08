"""Lossless representation, historical policy and pre-paid capacity admission."""
from copy import deepcopy
import json
from types import SimpleNamespace
import pytest
from edara.agent import context_structured_encoding as codec
from edara.agent.context_encoding import WIRE_ENCODING as OLD,render_wire_body,capsule_body
from edara.agent.store_v2 import StateStoreError


def material():
    return dict(query={'ordered':[True,1,1.0,None,[],{},'中文 café λ\n原文。'],
        'literal':[{'string_ref':3},{'table_columns':['x'],'table_rows':[[1]]},{'text_parts':[3,'raw']},
            {'literal_table_object':[['key',{'literal_text_parts':[['text_parts',[0]]]}]]}],
        'rows':[dict(source_id=str(i),definition='The frozen independent comparison retains every complete scientific qualification and original observation. '+str(i),
            unit='dimensionless',absolute_tolerance=1e-12,relative_tolerance=1e-9) for i in range(20)]},sources=[],source_columns=[])


def test_exact_round_trip_preserves_types_unicode_order_and_literal_markers():
    value=material()
    wire=codec.render(value)
    assert codec.expand(json.loads(wire))==value
    from edara.agent.contracts import canonical_json_bytes
    assert canonical_json_bytes(codec.expand(json.loads(wire)))==canonical_json_bytes(value)
    assert codec.render(dict(reversed(list(value.items()))))==wire
    selected,referenced=render_wire_body(value,encoding=codec.WIRE_ENCODING)
    assert len(selected.encode())<=len(render_wire_body(value,encoding=OLD)[0].encode())
    assert capsule_body(dict(query_encoding='references' if referenced else 'json',messages=[{}, {'content':selected}]))==value


def test_tampered_reference_tables_and_noncanonical_records_are_rejected():
    original=json.loads(codec.render(material()))
    for body in ({'string_ref':True},{'string_ref':999999},{'text_parts':[-1]},
            {'table_columns':['a','a'],'table_rows':[[1,2]]},
            {'table_columns':['a'],'table_rows':[[1,2]]},
            {'literal_table_object':[['x',1],['x',2]]}):
        damaged=deepcopy(original);damaged['body']=body
        with pytest.raises(StateStoreError):codec.expand(damaged)
    damaged=deepcopy(original);damaged['strings'].append('unused extra reference')
    with pytest.raises(StateStoreError,match='canonical'):codec.expand(damaged)


def test_policy_preserves_historical_views_and_does_not_reset_work_progress():
    from edara.agent.context_wire_policy import effective
    from edara.agent.research_work_policy import request_progress,admit
    from edara.agent.proposal_composition import PartCapacityUnavailable
    class View:
        state_ref=SimpleNamespace(sequence=10)
        def references(self,_):return [('old','old'),('new','new')]
        def version_sequence(self,_,key):return 4 if key=='old' else 9
        def read_blob(self,ref):return json.dumps({} if ref=='old' else {'wire_encoding':codec.WIRE_ENCODING}).encode()
        def continuation_metadata(self,ref):return json.loads(self.read_blob(ref))
        def get(self,*_):return None
    assert effective(View())==codec.WIRE_ENCODING
    assert effective(View(),{'source_state_ref':{'sequence':8}}) is None
    from edara.agent.context_wire_policy import validate_capture
    captured = dict(wire_encoding=codec.WIRE_ENCODING, query_encoding='json',
        messages=[dict(role='system', content='fixture'), dict(role='user', content=json.dumps(dict(query={})))])
    with pytest.raises(StateStoreError,match='historical encoding binding'):
        validate_capture(View(),dict(captured,state_ref={'sequence':8}))
    validate_capture(View(),dict(captured,state_ref={'sequence':9}))
    before=material();after=codec.expand(json.loads(codec.render(before)))
    common=dict(lineage='source',role='proposer',purpose='work',identities=['same'],action='repair')
    prior=request_progress(**common,bindings=before)
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(request_progress(**common,bindings=after),[dict(work_progress=prior)])


def test_repetition_overlap_and_small_documents_keep_a_complete_smallest_representation():
    for text in ('x','word '*200,'中文'*1000,'same exact source sentence. '*100):
        value={'query':{'left':text,'right':text},'sources':[]}
        encoded=codec.render(value)
        assert codec.expand(json.loads(encoded))==value
        selected,_=render_wire_body(value,encoding=codec.WIRE_ENCODING)
        assert len(selected.encode())<=len(render_wire_body(value)[0].encode())


def test_proven_mandatory_sources_block_before_any_new_dependency_charge(monkeypatch):
    from test_dependency_recheck import repaired_parts
    from edara.agent.proposal_parts_v8 import OwnedRunner
    from edara.agent.proposal_parts_v5 import decode_inputs
    from edara.agent.proposal_composition import PartCapacityUnavailable
    _,model,port,args,calls=repaired_parts()
    captured=[];original=OwnedRunner.prepare_procedures
    def capture(self,*args,**kwargs):captured.append(self);return original(self,*args,**kwargs)
    monkeypatch.setattr(OwnedRunner,'prepare_procedures',capture)
    port.design_experiment_parts(**args)
    runner=captured[0];before=len(calls)
    dependency=runner.auxiliary_cache['execution_dependencies/0']['authority_inputs']['dependencies']
    model.context_fits=lambda **kwargs: not decode_inputs(json.loads(kwargs['prompt'])['inputs']).get('task_view',{}).get('selected_sources')
    with pytest.raises(PartCapacityUnavailable,match='proven mandatory'):
        runner.prepare_procedures(dependency['execution_manifest'],dependency)
    assert len(calls)==before


def test_full_mandatory_input_skips_optional_enrichment_without_losing_sources(monkeypatch):
    from edara.agent import context_encoding
    from edara.agent.research_memory import (MemoryHit,MemoryQuery,MemoryResult,
        build_memory_item,build_context_capsule,validate_context_capsule)
    from edara.agent.research_context import request_token_upper_bound
    from edara.agent.store_v2 import ObjectRef,StateRef,digest
    hits=[]
    for index in range(8):
        text='Complete original source '+str(index)+' including its qualification and contrary evidence.'
        ref=ObjectRef('fixture','source','fixture.source/v1',digest(text),len(text.encode()))
        descriptor=build_memory_item(source_ref=ref,text_field='/text',source_text=text,start=0,end=len(text),roles=['proposer'],research_scope='scope')
        hits.append(MemoryHit(descriptor['memory_id'],None,ref,text,0,len(text),'active',1.0,index==0,'/text',descriptor))
    result=MemoryResult(MemoryQuery(StateRef('fixture',1,'a'*64),'proposer','scope','goal',(hits[0].memory_id,)), 'b'*64,tuple(hits),'lexical_baseline')
    encoded_optional=[]
    render=context_encoding.render_wire_body
    def observe(body,**kwargs):
        if any(not row[-1] for row in body.get('sources',[])):encoded_optional.append(True)
        return render(body,**kwargs)
    monkeypatch.setattr(context_encoding,'render_wire_body',observe)
    prompt={'scientific_material':{'hypothesis':'Preserve the complete mandatory definition.','parameter':0.125}}
    capsule=build_context_capsule(result,instructions='Keep all mandatory sources.',model_identity={'model':'fixture'},
        count_tokens=request_token_upper_bound,tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
        token_limit=10000,request_token_limit=10000,request_prompt=json.dumps(prompt),compact_request=True,
        capture_sources=True,optional_token_target=100,wire_encoding=codec.WIRE_ENCODING)
    assert not encoded_optional
    assert capsule_body(capsule)['query']==prompt
    assert capsule_body(capsule)['sources'][0][3]==hits[0].text
    assert capsule['required_ids']==[hits[0].memory_id]
    assert capsule['omitted_ids']==[hit.memory_id for hit in hits[1:]]
    assert validate_context_capsule(capsule)==capsule
