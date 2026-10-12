"""New paid work is bounded; immutable saved deliveries and science remain intact."""
import json
from copy import deepcopy
from types import SimpleNamespace
import pytest
from edara.agent import proposal_delivery_admission as admission
from edara.agent.proposal_composition import PartCapacityUnavailable
from edara.agent.research_work_policy import request_progress


def prompt(*, binding='old', action='generate', identities=('core',), name='core'):
    progress = request_progress(lineage='a'*64, role='proposer', purpose='part',
        identities=identities, bindings={'material':binding}, action=action)
    return json.dumps(dict(operation='proposal.composition.core', inputs=dict(
        composition=dict(role='proposer', node_id=name, work_progress=progress))))


class View:
    def __init__(self, monkeypatch, rows):
        self.objects = {}
        self.calls = []
        for index, (operation, phase, body) in enumerate(rows):
            key = 'call-'+str(index); req = 'request-'+str(index)
            self.calls.append((key,key)); self.objects[key] = dict(phase=phase,request_ref=req)
            self.objects[req] = dict(operation_id=operation,prompt=body)
        monkeypatch.setattr(admission, 'ObjectRef', SimpleNamespace(parse=lambda ref:ref))
        monkeypatch.setattr('edara.agent.output_context.scientific_prompt',lambda view,request:request['prompt'])
        monkeypatch.setattr('edara.agent.research_memory.context_query',lambda request:request['prompt'])
    def references(self, collection):
        return self.calls if collection=='model_calls' else ()
    def read_object(self, ref):
        return self.objects[ref]
    def get(self, collection, key):
        return self.objects.get(key)


def op(index, invocation='original'):
    return invocation+':model:proposer:'+str(index)


@pytest.mark.parametrize('renamed,batch', [(False,False),(True,False),(True,True)])
def test_third_expansion_or_renamed_batch_cannot_reset(monkeypatch,renamed,batch):
    initial = prompt(identities=('core','other') if batch else ('core',))
    repair = prompt(action='expand_output/65536',identities=('core','other') if batch else ('core',))
    view=View(monkeypatch,[(op(0),'received',initial),(op(1),'received',repair)])
    snapshot=deepcopy(view.objects)
    with pytest.raises(PartCapacityUnavailable,match='proposal_delivery_exhausted'):
        admission.admit(view,op(2,'renamed' if renamed else 'original'),
            prompt(action='expand_output/131072',name='renamed' if renamed else 'core'))
    assert view.objects == snapshot
    admission.admit(view,op(2),prompt(binding='new-scientific-material'))


def test_single_repair_and_transport_identity(monkeypatch):
    view=View(monkeypatch,[(op(0),'prepared',prompt()),(op(0),'received',prompt())])
    admission.admit(view,op(1),prompt(action='repair_format'))
    with pytest.raises(PartCapacityUnavailable,match='no_remedy'):
        admission.admit(view,op(1),prompt())


def test_old_third_saved_response_is_free_replay(monkeypatch):
    rows=[(op(i),'received',prompt(action='expand_output/'+str(32768*2**i))) for i in range(3)]
    view=View(monkeypatch,rows)
    admission.admit(view,op(2),rows[-1][2])
    with pytest.raises(PartCapacityUnavailable,match='exhausted'):
        admission.admit(view,op(3),prompt(action='repair_format'))


def test_prepared_third_request_is_fenced_before_send(monkeypatch):
    rows=[(op(i),'received' if i<2 else 'prepared',prompt(action='repair_format')) for i in range(3)]
    view=View(monkeypatch,rows)
    with pytest.raises(PartCapacityUnavailable,match='exhausted'):
        admission.admit(view,op(2),rows[-1][2])


def test_native_part_stops_after_one_repair(tmp_path,monkeypatch,request):
    import api_research_fixture as base
    import development_loop_fixture as fixture
    from test_agent_native_proposal import advance_to
    from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.output_context import scientific_prompt
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,full=True)
        request.addfinalizer(loop.research_context.close)
        # Isolate paid-delivery admission from unrelated joint-choice routing.
        from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
        monkeypatch.setattr(ProposalDesignCoordinator,'scientific_rejection_exhausted',lambda *a,**kw:False)
        advance_to(loop,policy,EXPERIMENT_DESIGN_CAPABILITY)
        transports[0].content_suffix=' invalid JSON suffix'
        before=transports[0].sends
        status=loop.step(created_at=base.NOW,policy_model=policy)
        assert transports[0].sends-before == 2, status
        rows=[]
        for key,ref in store.view().references('model_calls'):
            call=store.read_object(ref); req=store.read_object(ObjectRef.parse(call['request_ref']))
            if ':model:proposer:' not in req['operation_id']:
                continue
            body=json.loads(scientific_prompt(store.view(),req).split('\n<output_correction>',1)[0])
            if body.get('operation')=='proposal.composition.core':
                rows.append((call,req))
        assert len(rows)==2 and all(c['response_ref'] for c,r in rows)
        for call,req in rows:
            admission.admit(store.view(),req['operation_id'],scientific_prompt(store.view(),req))
        saved=deepcopy(rows)
        with pytest.raises(PartCapacityUnavailable,match='exhausted'):
            admission.admit(store.view(),rows[-1][1]['operation_id'].rsplit(':',1)[0]+':2',
                scientific_prompt(store.view(),rows[-1][1]))
        assert rows==saved and not subject.calls
        assert store.verify()['verdict']=='passed'


def test_direct_transport_cannot_send_prepared_third(monkeypatch):
    from edara.agent.model_transport import JournalModelTransport
    rows=[(op(i),'received' if i<2 else 'prepared',prompt(action='repair_format')) for i in range(3)]
    view=View(monkeypatch,rows)
    monkeypatch.setattr('edara.agent.model_transport.ObjectRef',SimpleNamespace(parse=lambda ref:ref))
    monkeypatch.setattr('edara.agent.method_document_recovery.excluded_calls',lambda view:set())
    monkeypatch.setattr('edara.agent.engineering_repair.assert_active_operation',lambda *a:None)
    monkeypatch.setattr('edara.agent.engineering_repair.assert_active_scope',lambda *a:None)
    transport=JournalModelTransport.__new__(JournalModelTransport)
    store=SimpleNamespace(view=lambda:view,read_object=view.read_object)
    transport.journal=SimpleNamespace(store=store,record=lambda key:view.objects[key])
    transport.ledger=None
    transport._validate_client=lambda request:None
    with pytest.raises(PartCapacityUnavailable,match='exhausted'):
        transport._obtain_once('call-2')


def test_other_consumers_keep_their_own_contracts(monkeypatch):
    view=View(monkeypatch,[])
    admission.admit(view,op(0),'ordinary unrelated prompt')
    admission.admit(view,'inv:model:scientific_reviewer:0',prompt())


def test_managed_context_keeps_original_atomic_binding(monkeypatch):
    rows=[(op(i),'received',prompt(binding='rendered-placeholder')) for i in range(2)]
    view=View(monkeypatch,rows)
    original_refs=view.references
    view.references=lambda group: [('p0','p0'),('p1','p1')] if group=='context_plans' else original_refs(group)
    view.reference=lambda group,key: key
    for i in range(2):
        view.objects['p'+str(i)]=dict(cause='input_capacity',operation_id=op(i),prompt=prompt(action='repair_format'))
    with pytest.raises(PartCapacityUnavailable,match='exhausted'):
        admission.admit(view,op(2),prompt(action='expand_output/131072'))
