"""Unknown extraction scope cannot be renewed by a task ID or added paper."""
import asyncio
import json
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft, ScienceResult
from edara.framework.domain.workspace import DecisionDraft
from edara.framework.storage import extraction_scope as scope, execution_maintenance as maintenance
from edara.framework.storage.resources import ResourceLedger, release_leaked_slot
from edara.framework.runtime.ownership import own_run
from edara.framework.providers import live
from test_science_storage import setup_science, authorize, add_document, candidate, finish, extract, saved, policy_request
from test_execution_maintenance import specification
from live_candidate_fixture import LiveCandidateFixture


def cancel(repo, task):
    observation=repo.observe()
    with repo.workspace.connection() as db: ordinal=db.execute('SELECT count(*) FROM decisions WHERE run_id=?',(repo.run_id,)).fetchone()[0]
    draft=DecisionDraft(action='cancel',cancel_task_ids=(task.task_id,),reason='Stop local failed worker without clearing its unknown operation.')
    call=saved(repo,repo.root_task(),f'cancel/{ordinal}',draft,request=policy_request(repo,ordinal,observation))
    repo.decide(ordinal,draft,observation,call)


def unknown_fixture(tmp_path, *, strict=False):
    repo=setup_science(tmp_path)
    if strict:
        with repo.workspace.transaction() as db:
            value=json.loads(repo._question(db,'method')['data']);value['scientific_coverage_contract']='edara.scientific-coverage/v1'
            db.execute('UPDATE questions SET data=? WHERE run_id=? AND target_id=?',(json.dumps(value),repo.run_id,'method'))
    acquire=authorize(repo,'acquire');_,doc,_,_=add_document(repo,acquire,label='original')
    author=authorize(repo,'extract');ledger=ResourceLedger(repo);op=author.task_id+'/unknown'
    ledger.prepare(op,author,{'frozen_extract_request':True});assert ledger.claim(op).status=='granted'
    ledger.unknown(op,'Response unavailable after dispatch');cancel(repo,author)
    return repo,acquire,author,doc,ledger,op


def test_unknown_only_scope_is_not_reoffered_even_after_cancel(tmp_path):
    repo,_,author,doc,ledger,op=unknown_fixture(tmp_path)
    before=ledger.row(op);view=repo.observe().research[0]
    assert doc.document_id in view['unextracted_document_ids']
    assert not view['available_extraction_document_ids']
    assert not any(a.get('work_kind')=='extract' for a in repo.legal_actions(repo.observe()))
    assert ledger.row(op)==before and ledger.claim(op).status=='unknown'


def test_new_paper_extracts_and_submits_without_replacing_unknown(tmp_path):
    repo,acquire,old,doc,ledger,op=unknown_fixture(tmp_path)
    original=deepcopy(ledger.row(op))
    _,fresh,_,_=add_document(repo,acquire,candidate('new-paper'),label='independent')
    finish(repo,acquire)
    new=extract(repo,document=fresh)
    assert repo.package(new).document_ids==(fresh.document_id,)
    assert doc.document_id not in {d.document_id for d in repo.documents(new)}
    assert repo.receipt(new.task_id).status=='recorded'
    assert ledger.row(op)==original
    with repo.workspace.connection() as db:
        assert not scope.conflicts(repo,db,new,repo._package(db,new))
    assert not any(a.get('work_kind')=='extract' for a in repo.legal_actions(repo.observe()))
    assert doc.document_id in repo.observe().research[0]['unextracted_document_ids']


def test_x41_new_document_module_submits_with_original_unknown_preserved(tmp_path):
    from test_extraction_module_coverage import module, atom, submit, read_required, receipts
    repo,acquire,old,doc,ledger,op=unknown_fixture(tmp_path,strict=True);before=deepcopy(ledger.row(op))
    source,new_doc,_,_=add_document(repo,acquire,candidate('new-paper'),label='independent');finish(repo,acquire)
    task=authorize(repo,'extract');package=repo.package(task)
    assert package.document_ids==(new_doc.document_id,)
    assert {item.document_id for item in package.extraction_requirements}=={new_doc.document_id}
    read_required(repo,task,new_doc.spans[0].span_id)
    receipt,_,_=submit(repo,task,ScienceDraft(kind='extract',text='Independent new source module, unresolved originals remain blocked.',
        atoms=(atom(new_doc),),extraction_coverage=(module(source,new_doc,atom_keys=('a',)),)))
    assert receipt.status=='recorded' and receipt.review_status=='not_reviewed'
    assert all(r['document_id']==new_doc.document_id for r in receipts(repo))
    assert ledger.row(op)==before and doc.document_id in repo.observe().research[0]['unextracted_document_ids']


@pytest.mark.parametrize('already_received',[False,True])
def test_preexisting_overlap_is_fenced_at_claim_and_submit(tmp_path,monkeypatch,already_received):
    repo,_,_,_,ledger,op=unknown_fixture(tmp_path)
    # Reproduce a task admitted by the old menu after the unknown operation.
    with monkeypatch.context() as old:
        old.setattr(scope,'blocked_documents',lambda *a:(set(),[]))
        old.setattr(scope,'require_disjoint',lambda *a:None)
        replacement=authorize(repo,'extract')
        if already_received:
            saved(repo,replacement,'prior-paid-response',ScienceDraft(kind='extract',text='Saved draft before the guard, not scientifically submitted.'))
    before=deepcopy(ledger.row(op))
    with pytest.raises(FrameworkError) as error:
        ledger.prepare(replacement.task_id+'/new-request',replacement,{'wrong_retry':True})
    assert error.value.code=='unresolved_extraction'
    with pytest.raises(FrameworkError) as error:
        repo.submit(replacement,ScienceResult(draft=ScienceDraft(kind='extract',text='Unbound overlapping replacement'),read_set=(),call_ids=()))
    assert error.value.code=='unresolved_extraction'
    assert ledger.row(op)==before
    with repo.workspace.connection() as db:
        assert db.execute('SELECT count(*) FROM operations WHERE task_id=?',(replacement.task_id,)).fetchone()[0]==int(already_received)
    repo.pause(True)
    with own_run(repo.root):pass
    release_leaked_slot(repo.workspace,account_id='fake',operation_id=op,reason='Fixture owner exited; only release the local slot, keep unknown/hold.')
    released=ledger.row(op)
    assert released['reserved_microusd']==before['reserved_microusd'] and released['send_count']==before['send_count']
    before=deepcopy(released)
    spec=specification(repo);spec['extraction_scope_guards']=[replacement.task_id]
    plan=maintenance.preview(repo,spec);receipt=maintenance.apply(repo,plan)
    assert not plan['grants'] and not plan['replay'] and plan['extraction_guards']
    assert maintenance.apply(repo,plan)==receipt and ledger.row(op)==before


def test_document_scope_is_content_based_not_run_or_document_label(tmp_path):
    repo,_,_,doc,_,_=unknown_fixture(tmp_path)
    original=doc.model_dump(mode='json');changed=deepcopy(original)
    changed['run_id']='different-run';changed['document_id']='different-document'
    changed['raw']['run_id']='different-run';changed['text']['run_id']='different-run'
    assert scope.document_key(original)==scope.document_key(changed)
    changed['text']['sha256']='f'*64
    assert scope.document_key(original)!=scope.document_key(changed)


def test_lineage_successor_keeps_unknown_document_scope(tmp_path):
    from edara.framework.storage.research_progress import install, VERSION
    repo,_,_,old_doc,ledger,op=unknown_fixture(tmp_path)
    successor=repo.workspace.create_run('literature_supported','science')
    acquire=authorize(successor,'acquire');_,new_doc,_,_=add_document(successor,acquire,label='original')
    assert scope.document_key(old_doc.model_dump(mode='json'))==scope.document_key(new_doc.model_dump(mode='json'))
    # The established X40 binding shape, with the original execution historical.
    with repo.workspace.transaction() as db:
        install(db)
        db.execute('INSERT INTO research_lineages VALUES (?,?,?,?,?)',('fixture-lineage','science','method','fixture-question',VERSION))
        db.execute("INSERT INTO research_run_bindings VALUES (?,?,?,'historical',NULL)",(repo.run_id,'method','fixture-lineage'))
        db.execute("INSERT INTO research_run_bindings VALUES (?,?,?,'current',?)",(successor.run_id,'method','fixture-lineage',repo.run_id))
    before=deepcopy(ledger.row(op));view=successor.observe().research[0]
    assert not view['available_extraction_document_ids']
    assert view['unresolved_extraction_operations'][0]['operation_id']==op
    assert not any(a.get('work_kind')=='extract' for a in successor.legal_actions(successor.observe()))
    assert ledger.row(op)==before


def test_live_unknown_response_no_new_extract_send_and_checkpoint_replay(tmp_path,monkeypatch):
    f=LiveCandidateFixture(tmp_path,monkeypatch);acquire=f.dispatch('acquire');f.execute(acquire);task=f.dispatch('extract')
    sends=[]
    async def interrupted(prepared,profile):
        sends.append(prepared);raise FrameworkError('outcome_unknown','Model response unavailable after dispatch: ReadError')
    monkeypatch.setattr(live,'send_raw',interrupted)
    with pytest.raises(FrameworkError):f.execute(task)
    f.repo.report_failure(task.task_id,'outcome_unknown','Model response unavailable after dispatch: ReadError')
    row=next(r for r in f.calls.rows() if r['task_id']==task.task_id and r['phase']=='outcome_unknown')
    before=deepcopy(row)
    assert row['send_count']==1 and row['reserved_microusd']>0
    assert not any(a.get('work_kind')=='extract' for a in f.repo.legal_actions(f.repo.observe()))
    f.reopen()
    with pytest.raises(FrameworkError):f.execute(task)
    assert len(sends)==1 and f.calls.ledger.row(row['operation_id'])==before
