"""A fresh derivation gets explicit bounded work; original counters never disappear.

These are work-accounting tests. Query metadata is synthetic, never claimed as
verified search evidence. Full scientific gate/projection uses separate fixed-HTTP workflows.
"""
import pytest
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import atom_evidence as evidence, research_rounds
from edara.framework.policy.entrypoints import start_job,finish_job
from tests.framework.test_research_rounds import research,CAP
from tests.framework.test_fresh_source_processing import raw_input,admit,start_fresh,TEXT


def target_for(db,paper,limits=None):
    identity=db.fetchone("SELECT evidence_id FROM evidence WHERE paper_id=? AND kind='atom' ORDER BY rowid LIMIT 1",(paper,))['evidence_id']
    return evidence.make_target(evidence.atom_binding(db.conn,identity),'counterexample','Check the exact source proposition and its conditions',limits or evidence.DEFAULT_LIMITS)


def turn(db,target,label):
    job=start_job(db,kind='work_accounting_fixture',phase='policy_actions',payload={'label':label})
    with job_scope(db,job):
        evidence.begin_round(db.conn,target,job,['One fixed work-accounting query'])
        value=evidence.finish_round(db.conn,target,job,{'cards':[],'reads':[],'search_outcome':'no_hits'})
        finish_job(db,job,result=value)
    return value


def test_fresh_identical_atom_keeps_history_and_exposes_explicit_new_allowance(research,monkeypatch):
    db,service,contract=research
    _,sha=raw_input(db)
    monkeypatch.setattr('edara.framework.p1a.ingest._pdf_text',lambda *a,**k:TEXT)
    old=admit(db,sha,key='old-accounting-source')
    old_target=target_for(db,old['paper_id'],{**evidence.DEFAULT_LIMITS,'max_no_progress_rounds':99})
    with execution_scope(db,kind='old-work-fixture',config={'mode':'fake'},budget_microusd=CAP) as execution:
        for index in range(3):turn(db,old_target,'old-'+str(index))
        RuntimeService(db.conn).finish(execution['execution_id'],result={'test':'work counters only'})
    original=[dict(x) for x in db.conn.execute('SELECT * FROM policy_evidence_rounds ORDER BY rowid')]
    rid=start_fresh(db,service,contract,sha)['round_id']
    new=admit(db,sha,round_id=rid,key='new-accounting-source')
    target=target_for(db,new['paper_id'])
    assert evidence.observation(db.conn)==[]  # Old needs remain stored, outside the fresh model observation.
    assert old_target['atom_id']!=target['atom_id']
    assert evidence._responsibility_key(db.conn,old_target)==evidence._responsibility_key(db.conn,target)
    state=evidence.need_state(db.conn,target)
    assert state['rounds']==3 and state['current_counters']['rounds']==0
    assert state['historical_need_ids']==[old_target['need_id']]
    assert state['cumulative_limits']['max_rounds']==6
    assert state['stop_reason'] is None
    # The independent scientific gate is not under test in this counter fixture.
    monkeypatch.setattr('edara.framework.policy.topic_core.require_exploration_target',lambda *a,**k:None)
    with execution_scope(db,kind='fresh-work-fixture',config={'mode':'fake','round_id':rid,'processing_policy':research_rounds.FRESH_PROCESSING},budget_microusd=CAP) as execution:
        turn(db,target,'new-1')
        state=evidence.need_state(db.conn,target)
        assert state['rounds']==4 and state['current_counters']['rounds']==1
        assert state['historical_counters']=={'rounds':3,'queries':3,'reads':0}
        assert state['queries']==4
        assert db.fetchone('SELECT COUNT(*) n FROM policy_evidence_need_lineage')['n']==1
        RuntimeService(db.conn).finish(execution['execution_id'],result={'test':'work counters only'})
    actual=[dict(x) for x in db.conn.execute('SELECT * FROM policy_evidence_rounds ORDER BY rowid')]
    assert actual[:len(original)]==original
    assert RuntimeService(db.conn).budget()['limit_microusd']==CAP
    different={**target,'conditions':['A materially different condition']}
    assert evidence._responsibility_key(db.conn,different)!=evidence._responsibility_key(db.conn,target)
