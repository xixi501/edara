import hashlib
import json
import pytest
from evaluation.native_scenario_hooks import SourceAccessFailure, ProcessInterruptions, SourceChallenge
from edara.agent.store_v2 import StateStoreError
from edara.agent.contracts import canonical_json_bytes
from edara.errors import SearchAPIError
import native_proposal_fixture as f


def test_source_fault_receipt_matches_access_and_resume_does_not_inject_twice(tmp_path):
    requests=[]
    class Provider:
        def search(self, provider, query):
            requests.append((provider,query))
            return [{'title':'synthetic source'}]
    with f.open_store(tmp_path/'run',create=True) as store:
        fault=SourceAccessFailure(Provider(),store,tmp_path/'fault.json','a'*64)
        query={'query_id':'synthetic-query','text':'diffusion correction'}
        with pytest.raises(SearchAPIError) as raised:
            fault.search('arxiv',query)
        assert raised.value.category=='provider_unavailable_validation_fault' and not requests
        receipt=json.loads((tmp_path/'fault.json').read_bytes())
        assert receipt['request_sha256']==hashlib.sha256(canonical_json_bytes({'provider':'arxiv','query':query})).hexdigest()
        assert receipt['actual_network_dispatched'] is False
        resumed=SourceAccessFailure(Provider(),store,tmp_path/'fault.json','a'*64)
        assert resumed.search('arxiv',query)==[{'title':'synthetic source'}]
        assert requests==[('arxiv',query)]


def test_initial_source_fault_recovers_without_an_atom_and_preserves_prefix(tmp_path):
    import control_fixture as control
    from edara.agent.store_v2 import ObjectRef
    receipt = tmp_path/'fault.json'
    for initial in (True,False):
        with control.open_store(tmp_path/'run',create=initial) as store:
            loop,policy,policy_transport,*_ = control.setup(store,initialize=initial)
            search = loop.registry.resolve('literature.search')
            search.search_port = SourceAccessFailure(search.search_port,store,receipt,'c'*64)
            if initial:
                policy_transport.choose_action = lambda view, default: next(
                    (action for action in view['legal_actions']
                     if action['capability_id'] == 'literature.search'
                     and action['plan_node_id'].endswith('-q1')),
                    default,
                )
                for _ in range(16):
                    loop.step(created_at=control.NOW,policy_model=policy)
                    records = [ref for _,ref in store.view().references('research_artifacts')
                               if ref.object_schema == 'edara.literature-search-receipt/v2'
                               and store.read_object(ref)['validation_injected']]
                    if records:
                        source_ref = records[0]
                        source = store.read_object(source_ref)
                        break
                else:
                    pytest.fail('Initial source failure did not preserve its access receipt.')
                # This query declares only the unavailable provider. Recovery
                # follows the real empty receipt, not the injection marker.
                assert all(p['status']=='unavailable' for p in source['provider_attempts'])
                assert not source['candidates']
                failed = [ref for _,ref in store.view().references('action_attempts')
                              if store.read_object(ref)['result']['reason_code']=='search_provider_unavailable_requires_retry']
                assert len(failed)==1
                failure = store.read_object(failed[0])
                assert failure['result']['state'] == 'failed'
                assert failure['result']['failure_class'] == 'resource_unavailable'
                assert failure['result']['outcome'] == 'not_assessed'
                before=loop.status()['usage']
                retained = {key:ref for key,ref in store.view().references('plan_nodes')
                            if store.read_object(ref)['node']['state']=='verified'}
                assert not any(ref.object_schema=='edara.technical-atom-set/v1'
                               for _,ref in store.view().references('research_artifacts'))
            else:
                status=loop.run(clock=lambda:control.NOW,policy_model=policy)
                assert status['status']=='completed'
                assert status['usage']['steps']>before['steps']
                assert store.read_object(source_ref) == source
                assert store.read_object(failed[0]) == failure
                for key,ref in retained.items():
                    assert store.view().reference('plan_nodes',key)==ref
            assert store.verify()['verdict']=='passed'


def test_interruption_hooks_preserve_committed_prefix_and_saved_response(tmp_path):
    class Stopped(BaseException):
        def __init__(self,code):self.code=code
    def stop(code):raise Stopped(code)
    receipts=tmp_path/'receipts';receipts.mkdir()
    observed=[]
    for expected_exit in (86,87,None):
        with f.open_store(tmp_path/'run',create=not observed) as store:
            loop,policy,transports=f.setup(store,initialize=not observed)
            hooks=ProcessInterruptions(receipts,'b'*64,exit_process=stop)
            hooks.bind_store(store)
            for port in loop.model_ports:hooks.bind_journal(port.transport.journal)
            if expected_exit:
                with pytest.raises(Stopped) as raised:
                    loop.run(clock=lambda:f.NOW,policy_model=policy)
                assert raised.value.code==expected_exit
                observed.append(expected_exit)
            else:
                assert loop.run(clock=lambda:f.NOW,policy_model=policy)['status']=='completed'
                receipt=json.loads((receipts/'proposal-response-received.json').read_bytes())
                call=store.view().get('model_calls',receipt['call_id'])
                assert call['phase']=='committed' and call['response_ref']==receipt['response_ref']
            assert store.verify()['verdict']=='passed'
    assert observed==[86,87]


def test_source_challenge_is_bound_and_does_not_prescribe_the_review(tmp_path):
    class Stopped(BaseException):
        pass
    def stop(code):
        assert code == 88
        raise Stopped()
    class Reviewer:
        def call(self, **request):
            self.request = json.loads(request['prompt'])
            return {'verdict':'accepted','issues':[]}, {'independent':True}, {}
    model = Reviewer()
    prompt = json.dumps(dict(operation='review_design', review_history=[], inputs={
        'candidate':{'hypothesis':'Synthetic bounded hypothesis'},
        'evidence_view':{'evidence':[{'evidence_id':'source-1',
                                    'source_quote':'Only a linear, contractive system was measured.'}]}}))
    with f.open_store(tmp_path/'run',create=True) as store:
        hook = SourceChallenge(model,store,tmp_path,exit_process=stop)
        with pytest.raises(Stopped):
            hook.call(system='independent reviewer',prompt=prompt)
        snapshot = tmp_path/'challenge-input.json'
        challenge = dict(snapshot_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest(),
            evidence_id='source-1',source_quote='Only a linear, contractive system',
            question='Does this support the nonlinear scope of the candidate?')
        path = tmp_path/'challenge.json'
        for field, value in [('snapshot_sha256','0'*64),('evidence_id','unavailable-source'),
                             ('source_quote','Invented source observation')]:
            path.write_text(json.dumps(challenge | {field:value}),encoding='utf-8')
            with pytest.raises(StateStoreError):
                hook.call(system='independent reviewer',prompt=prompt)
        path.write_text(json.dumps(challenge),encoding='utf-8')
        result = hook.call(system='independent reviewer',prompt=prompt)
        assert result[0] == {'verdict':'accepted','issues':[]}
        assert model.request['review_history'] == []
        assert model.request['source_challenge']['authority'] == 'question_only_not_a_verdict'
        assert model.request['inputs'] == json.loads(prompt)['inputs']
        path.write_text(json.dumps(dict(snapshot_sha256=challenge['snapshot_sha256'],
                                       status='no_supported_challenge')),encoding='utf-8')
        hook.call(system='independent reviewer',prompt=prompt)
        assert 'source_challenge' not in model.request


def test_source_challenge_runs_through_native_journal_and_completion(tmp_path):
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
    class Stopped(BaseException):
        pass
    def stop(code):
        assert code == 88
        raise Stopped()
    receipts=tmp_path/'receipts'; receipts.mkdir()
    for initial in (True, False):
        with f.open_store(tmp_path/'run',create=initial) as store:
            loop,policy,_=f.setup(store,initialize=initial)
            reviewer=loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer
            reviewer.model=SourceChallenge(reviewer.model,store,receipts,exit_process=stop)
            if initial:
                with pytest.raises(Stopped):
                    loop.run(clock=lambda:f.NOW,policy_model=policy)
                path=receipts/'challenge-input.json'
                source=json.loads(path.read_bytes())['inputs']['evidence_view']['evidence'][0]
                (receipts/'challenge.json').write_text(json.dumps(dict(
                    snapshot_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    evidence_id=source['evidence_id'],source_quote=source['source_quote'],
                    question='Does this synthetic source establish the claimed scope?')),encoding='utf-8')
            else:
                assert loop.run(clock=lambda:f.NOW,policy_model=policy)['status']=='completed'
                requests=[store.read_object(ref) for _,ref in store.view().references('model_requests')]
                queries=[json.loads(r['messages'][1]['content']).get('query','') for r in requests]
                assert any('source_challenge' in json.loads(query) for query in queries
                           if query.lstrip().startswith('{'))
            assert store.verify()['verdict']=='passed'
