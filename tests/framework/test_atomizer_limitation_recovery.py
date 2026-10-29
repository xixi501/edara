"""Unambiguous singular source limitations remain scientific evidence, without rebuying."""
from copy import deepcopy
import hashlib
import json

import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import consumed_output_receipt
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_projection import ATOMIZER_LIMITATION_VERSION, recover_projection
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.agents import Atomizer
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.policy.cli import main
from edara.framework.policy.entrypoints import finish_job
from tests.framework.test_output_execution import db, _http_transport
from tests.framework.test_execution_operations import _job
from tests.framework.test_p1a_live_ledger import _profile


ATOM_QUOTE = "The mechanism changes a bounded source property under the stated condition."
STATEMENT_QUOTE = "The observed result concerns only the source study and its original comparison."
SECTION = {"section_id":"section-fixture", "paper_id":"paper-fixture", "title":"Source section",
           "text":ATOM_QUOTE+"\n"+STATEMENT_QUOTE}


def original_output():
    return {"section_title":SECTION['title'],
        "atoms":[{"claim":"A bounded mechanism", "mechanism":"The source mechanism", "conditions":["Source condition"],
                  "effect":"A bounded change", "limitation":"  Preserve this exact atom limitation.  ", "quote":ATOM_QUOTE}],
        "statements":[{"claim":"A bounded comparison", "dataset":"Source dataset", "metric":"Source measure",
            "baseline":"Original comparator", "result":"Reported source result", "conditions":[],
            "limitation":"Related-work claim without quantitative result.", "quote":STATEMENT_QUOTE}]}


def frozen_contract():
    return contract_for_call('atomize',json.dumps({'section_title':SECTION['title'],'section_text':SECTION['text']}))


def request(contract):
    return {'output_contract':contract.model_dump(mode='json',by_alias=True)}


def test_exact_missing_plural_alias_keeps_every_other_scientific_value():
    raw=original_output();before=deepcopy(raw);contract=frozen_contract()
    result=recover_projection(raw,contract,request(contract))
    expected=deepcopy(raw);expected.pop('section_title')
    for group in ('atoms','statements'):
        value=expected[group][0].pop('limitation');expected[group][0]['limitations']=[value]
    assert result['payload']==expected and raw==before
    assert result['recovery_protocol']==ATOMIZER_LIMITATION_VERSION
    assert len([c for c in result['changes'] if c['rule']=='declared_atomizer_limitation'])==2
    assert result['metadata']=={'section_title':SECTION['title']}
    assert decode_output(result['payload'],contract)['payload']==expected


@pytest.mark.parametrize('defect', ['null','empty','whitespace','number','object','list','plural_empty','plural_present',
    'target_scalar','target_nonstring','target_boolean_schema','source_declared','foreign_role','no_frozen','changed_contract','unrelated_field'])
def test_ambiguous_or_unbound_limitation_stays_blocked(defect):
    raw=original_output();raw['atoms']=[];data=frozen_contract().model_dump(mode='json',by_alias=True)
    item=raw['statements'][0];schema=data['schema']['$defs']['StatementDraft']['properties']
    if defect in {'null','empty','whitespace','number','object','list'}:
        item['limitation']={'null':None,'empty':'','whitespace':'  ','number':1,'object':{'text':'scientific limit'},'list':['scientific limit']}[defect]
    elif defect=='plural_empty':item['limitations']=[]
    elif defect=='plural_present':item['limitations']=['Existing source limitation']
    elif defect=='target_scalar':schema['limitations']={'type':'string'}
    elif defect=='target_nonstring':schema['limitations']={'type':'array','items':{'type':'integer'}}
    elif defect=='target_boolean_schema':schema['limitations']={'type':'array','items':True}
    elif defect=='source_declared':schema['limitation']={'type':'string'}
    elif defect=='foreign_role':data['role']='another_extractor'
    elif defect=='unrelated_field':item['note']='Keep an undeclared scientific observation'
    contract=OutputContract.model_validate(data);saved=request(contract)
    if defect=='no_frozen':saved={}
    elif defect=='changed_contract':saved['output_contract']['semantic_validator']='different/v1'
    original=deepcopy(raw)
    assert recover_projection(raw,contract,saved) is None and raw==original


def test_paid_original_recovers_locally_then_atomizer_persists_exact_limits(db,monkeypatch,capsys):
    raw=original_output();sent=_http_transport(monkeypatch,raw);profile=_profile()
    client=LiveModelClient(db,profile,budget_microusd=100_000);agent=Atomizer(db,client)
    db.execute('INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)',
               (SECTION['paper_id'],'Fixture source','fixture','fixture-sha','fixture','fake','parsed',now()))
    db.execute('INSERT INTO sections VALUES(?,?,?,?,?,?,?,?,?)',
               (SECTION['section_id'],SECTION['paper_id'],0,SECTION['title'],SECTION['text'],
                hashlib.sha256(SECTION['text'].encode()).hexdigest(),1,0,now()))
    db.conn.commit()
    with execution_scope(db,kind='original-atomizer',budget_microusd=100_000) as execution:
        _job(db,'original-atomizer')
        with monkeypatch.context() as old:
            old.setattr('edara.framework.execution.output_projection.recover_projection',lambda *args:None)
            with pytest.raises(OutputIssue):agent.run(SECTION['paper_id'],SECTION,'original-atomizer')
        origin=client.last_call_id
        finish_job(db,'original-atomizer',status='blocked',error='Original undeclared singular limitation')
        RuntimeService(db.conn).finish(execution['execution_id'],'waiting',result={'status':'output_blocked'})
    operation=OperationService(db.conn).get(origin)
    protected={key:deepcopy(operation[key]) for key in ('request_json','profile_json','raw','attempts','original_processing')}
    failures=[dict(x) for x in db.fetchall("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'",(origin,))]
    fees=[dict(x) for x in db.fetchall('SELECT * FROM execution_settlements')]
    old_job=dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',('original-atomizer',)))
    assert db.fetchone('SELECT COUNT(*) n FROM evidence')['n']==0
    args=['--workspace',str(db.path.parent),'--operation',origin]
    assert main(['output-recovery-preview',*args])==0
    preview=json.loads(capsys.readouterr().out)
    assert preview['status']=='ready' and preview['recovery_protocol']==ATOMIZER_LIMITATION_VERSION
    recover=['output-recover',*args,'--raw-id',operation['raw']['raw_id'],
             '--expected-request-hash',operation['request_hash'],'--idempotency-key','atomizer-alias:'+origin]
    assert main(recover)==0
    applied=json.loads(capsys.readouterr().out)
    assert applied['status']=='completed'
    assert main(recover)==0
    assert json.loads(capsys.readouterr().out)['execution_id']==applied['execution_id']
    receipt=consumed_output_receipt(db.conn,origin)
    assert receipt['raw_result']==raw
    assert ATOMIZER_LIMITATION_VERSION in db.fetchone(
        'SELECT processor_version FROM execution_processing WHERE processing_id=?',(receipt['processing_id'],))['processor_version']
    with execution_scope(db,kind='atomizer-consumer',budget_microusd=0):
        _job(db,'atomizer-consumer')
        assert client.resume_operation(origin,job_id='atomizer-consumer')==receipt['result']
        result=agent.run(SECTION['paper_id'],SECTION,'atomizer-consumer')
        assert result['admitted']==2 and result['rejected']==0
        assert agent.run(SECTION['paper_id'],SECTION,'atomizer-consumer')==result
    evidence=[dict(x) for x in db.fetchall('SELECT * FROM evidence ORDER BY kind')]
    assert len(evidence)==2
    for item in evidence:
        group='atoms' if item['kind']=='atom' else 'statements'
        assert json.loads(item['payload'])['limitations']==[raw[group][0]['limitation']]
        assert item['quote']==raw[group][0]['quote'] and item['call_id']==origin
        assert item['review_status']=='not_reviewed'  # Representation is not independent scientific approval.
    after=OperationService(db.conn).get(origin)
    assert {key:after[key] for key in protected}==protected
    assert [dict(x) for x in db.fetchall("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'",(origin,))]==failures
    assert [dict(x) for x in db.fetchall('SELECT * FROM execution_settlements')]==fees
    assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',('original-atomizer',)))==old_job
    assert len(sent)==1 and db.fetchone('SELECT COUNT(*) n FROM calls')['n']==1
