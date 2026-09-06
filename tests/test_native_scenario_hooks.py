import hashlib
import json
import pytest
from evaluation.native_scenario_hooks import SourceAccessFailure, ProcessInterruptions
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
