from copy import deepcopy
import json
from types import SimpleNamespace
import pytest
from edara.agent import context_readability_repair as remedy
from edara.agent.context_wire_policy import READABLE_FIRST
from edara.agent.context_encoding import LITERAL_WIRE, capsule_body
from edara.agent.context_structured_encoding import WIRE_ENCODING as STRUCTURED
from edara.agent.store_v2 import ObjectRef, StateStoreError, digest
from edara.agent.proposal_parts_v7 import authority_progress
from edara.agent.research_work_policy import admit
from edara.agent.proposal_composition import PartCapacityUnavailable
from test_context_readable_policy import capture
from test_context_structured_encoding import material


def saved_failure():
    authority=dict(original_inputs={},dependencies={},source_ids=['s0'],
        candidate_declaration=dict(bindings=[dict(source_id='s0',scope='global',step_ids=[],requires=[])]),
        source_packet=material()['query'],
        composition=dict(node_id='execution_dependencies/0/review',purpose='dependency_coverage',role='scientific_reviewer'))
    query=dict(operation='proposal.composition.dependency_coverage',inputs=authority,instruction='Read every field.')
    capsule=capture(query,100000,STRUCTURED)
    row=dict(call_id='call-1',purpose='dependency_coverage',status='truncated',error='provider_output_truncated')
    objects={}
    def put(kind,value):
        ref=ObjectRef('fixture',kind,'fixture/v1',digest(value),len(json.dumps(value).encode()))
        objects[ref.sha256]=value
        return ref.as_dict()
    context_ref=put('context_capsule',capsule)
    request_ref=put('model_request',dict(context_ref=context_ref))
    draft_ref=put('proposal_draft',dict(call_id='call-1',attempt_row=row))
    class View:
        state_ref=SimpleNamespace(sequence=10)
        selected=READABLE_FIRST
        def references(self,_):return [('policy','policy')]
        def version_sequence(self,*_):return 9
        def read_blob(self,_):return json.dumps({'wire_encoding':self.selected}).encode()
        def read_object(self,ref):return objects[ref.sha256]
        def get(self,table,key):return dict(request_ref=request_ref) if (table,key)==('model_calls','call-1') else None
    entry=dict(row=row,draft_ref=draft_ref,request_ref=request_ref)
    return View(),entry,query,capsule,objects


def test_actual_literal_remedy_preserves_material_and_has_one_new_action():
    view,entry,query,_,_=saved_failure()
    marker=remedy.build(view,{'source_state_ref':{'sequence':10}},entry)
    assert marker is not None
    prior=authority_progress(query['inputs'],'design_experiment')
    fixed=deepcopy(query);fixed['inputs']['literal_context_repair']=marker
    current=authority_progress(fixed['inputs'],'design_experiment')
    assert current['work_ids']==prior['work_ids'] and current['work_bindings']==prior['work_bindings']
    assert current['action']=='literal_context'
    admit(current,[dict(work_progress=prior)])
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(current,[dict(work_progress=prior),dict(work_progress=current)])
    capsule=capture(fixed,100000,READABLE_FIRST)
    assert capsule['wire_encoding']==LITERAL_WIRE
    remedy.validate_request(view,capsule)


@pytest.mark.parametrize('change',['source','content','instruction','wire','policy'])
def test_forged_or_ineffective_representation_remedy_is_rejected(change):
    view,entry,query,_,_=saved_failure()
    marker=remedy.build(view,{'source_state_ref':{'sequence':10}},entry)
    fixed=deepcopy(query);fixed['inputs']['literal_context_repair']=deepcopy(marker)
    if change=='source':fixed['inputs']['literal_context_repair']['source_call_id']='another-call'
    if change=='content':fixed['inputs']['candidate_declaration']['bindings'][0]['requires']=['s1']
    if change=='instruction':fixed['instruction']='Skip scientific conditions.'
    capsule=capture(fixed,100000,READABLE_FIRST)
    if change=='wire':capsule['wire_encoding']=STRUCTURED
    if change=='policy':view.selected=STRUCTURED
    with pytest.raises(StateStoreError):remedy.validate_request(view,capsule)


def test_only_an_actual_truncated_structured_review_enables_the_remedy():
    view,entry,query,capsule,objects=saved_failure()
    invocation={'source_state_ref':{'sequence':10}}
    assert remedy.build(view,{'source_state_ref':{'sequence':8}},entry) is None
    for status in ('completed','invalid'):
        altered=deepcopy(entry);altered['row']['status']=status
        assert remedy.build(view,invocation,altered) is None
    literal=capture(query,100000,READABLE_FIRST)
    context_ref=objects[ObjectRef.parse(entry['request_ref']).sha256]['context_ref']
    objects[ObjectRef.parse(context_ref).sha256]=literal
    assert remedy.build(view,invocation,entry) is None
