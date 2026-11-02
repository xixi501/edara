"""Failure-family checks at the same boundaries used by the real mainline."""
import json
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.shape_recovery import specification, apply_fields
from edara.framework.policy.research_scope import focused, query_contract, require_queries


@pytest.mark.parametrize('used,rounds,verdict,minimum,maximum', [
    (0, 0, None, 4, 8), (1, 1, None, 3, 7), (3, 1, None, 1, 5),
    (4, 1, 'needs_more', 1, 4), (6, 1, 'needs_more', 1, 2)])
def test_query_allowance_uses_remaining_core_budget(used, rounds, verdict, minimum, maximum):
    usage = dict(queries=used, rounds=rounds, evaluations=int(verdict is not None), latest_verdict=verdict)
    bounds = query_contract(focused(), usage, {'queries': 44, 'reads': 18})
    assert (bounds['min_queries'], bounds['max_queries']) == (minimum, maximum)
    for size in range(10):
        if minimum <= size <= maximum:
            require_queries(['query'] * size, bounds)
        else:
            with pytest.raises(FrameworkError) as caught:
                require_queries(['query'] * size, bounds)
            assert caught.value.diagnostics['failures'][0]['field_path'] == 'queries'


def test_total_stage_allowance_is_not_a_per_member_allowance():
    usage = dict(queries=4, rounds=1, evaluations=1, latest_verdict='needs_more')
    bounds = query_contract(focused(), usage, {'queries': 119})
    assert bounds['max_queries'] == bounds['stage_remaining'] == 1
    with pytest.raises(FrameworkError):
        require_queries(['one', 'two'], bounds)


def test_incomplete_initial_search_keeps_original_round_and_stage_limits():
    usage = dict(queries=3, rounds=1, evaluations=0, latest_verdict=None)
    bounds = query_contract(focused(), usage, {'queries': 44})
    assert bounds['blocking_reason'] is None and bounds['min_queries'] == 1
    assert query_contract(focused(), {**usage, 'queries': 4}, {'queries': 45})[
        'blocking_reason'] == 'atom_evidence_evaluation_required'
    assert query_contract(focused(), {**usage, 'rounds': 2}, {'queries': 44})[
        'blocking_reason'] == 'atom_evidence_core_round_limit'
    assert query_contract(focused(), usage, {'queries': 120})[
        'blocking_reason'] == 'atom_evidence_query_limit'


def test_semantic_wrapper_cannot_hide_receipt_integrity_failure():
    from edara.framework.policy.failure_recovery import classify
    issue=OutputIssue('A consumer rejected publication',classification='semantic_contract',
        original_error={'code':'topic_core_receipt_mismatch','message':'Unverified publication binding'})
    failure=classify(issue,effects='recorded')
    assert failure['category']=='integrity' and failure['next_action']=='pause_for_reconciliation'


@pytest.mark.parametrize('fault', ['extra', 'missing', 'type', 'reference'])
def test_schema_repair_changes_only_declared_failed_fields(fault):
    contract = OutputContract(role='policy_evidence_assessment', semantic_validator='fixture/v1', schema={
        'type': 'object', 'properties': {'verdict': {'enum': ['supports', 'insufficient']},
            'reason': {'type': 'string'}, 'evidence_refs': {'type': 'array', 'items': {'enum': ['e1']}}},
        'required': ['verdict', 'reason', 'evidence_refs']})
    value = {'verdict': 'insufficient', 'reason': 'Original negative judgment', 'evidence_refs': []}
    if fault == 'extra': value['unexpected_flag'] = False
    if fault == 'missing': del value['reason']
    if fault == 'type': value['evidence_refs'] = 'e1'
    if fault == 'reference': value['evidence_refs'] = ['foreign']
    specs = specification(value, contract)
    patches = {'repairs': [{'field': s['field'], 'operation': s['operation'],
        **({'value': 'Missing explanation' if s['path'] == ['reason'] else 'e1' if
             s['path'] == ['evidence_refs', 0] else ['e1']} if s['operation'] == 'set' else {})} for s in specs]}
    result = apply_fields(value, patches, specs, contract)
    assert result['verdict'] == 'insufficient'
    assert isinstance(result['reason'], str)
    assert not specification(result, contract)


from edara.framework.execution.output_catalog import _MODELS, _AUTHORS
from edara.framework.policy.topic_core import ROLES

@pytest.mark.parametrize('role', sorted(set(_MODELS) | set(ROLES.values()) |
    {'research_reviewer', 'research_arbiter', 'policy_audit'} | {'policy_author_' + k for k in _AUTHORS}))
@pytest.mark.parametrize('fault', ['missing', 'type', 'extra', 'reference', 'quantity', 'combined',
                                 'empty_enum', 'empty_boolean', 'empty_combined'])
def test_registered_consumers_repair_original_response_once(tmp_path, monkeypatch, role, fault):
    from tests.framework.test_execution_operations import _job, _raw
    from tests.framework.test_p1a_live_ledger import _profile
    from edara.framework.p1a.db import Database
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.correction import consumed_output_receipt
    db = Database(tmp_path/'research.db')
    contract = OutputContract(role=role, semantic_validator='fixture/v1', schema={
        'type': 'object', 'properties': {'verdict': {'enum': ['insufficient']},
            'reason': {'type': 'string'}, 'evidence_refs': {'type': 'array', 'items': {'enum': ['e1']}, 'maxItems': 2}},
        'required': ['verdict', 'reason', 'evidence_refs']})
    good = {'verdict': 'insufficient', 'reason': 'Preserve the actual negative assessment.', 'evidence_refs': ['e1']}
    if fault.startswith('empty_'):
        schema = contract.model_dump(mode='json', by_alias=True)
        schema['schema']['properties']['evidence_refs']['items'] = False if fault == 'empty_boolean' else {'enum': []}
        contract = OutputContract.model_validate(schema)
        good['evidence_refs'] = []
    bad = deepcopy(good)
    if fault == 'missing': del bad['reason']
    if fault in {'type', 'combined'}: bad['reason'] = 7
    if fault in {'extra', 'combined'}: bad['unexpected_flag'] = False
    if fault in {'reference', 'combined'}: bad['evidence_refs'] = ['unbound-reference']
    if fault == 'quantity': bad['evidence_refs'] = ['e1'] * 3
    if fault.startswith('empty_'): bad['evidence_refs'] = ['unavailable-read']
    if fault == 'empty_combined': bad['reason'] = 7
    sent = []
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content']); sent.append(packet)
        if packet.get('mode') == 'schema_repair':
            repairs = []
            for spec in packet['repair_specification']:
                patch = {'field': spec['field'], 'operation': spec['operation']}
                if spec['operation'] == 'set':
                    patch['value'] = good[spec['path'][0]]
                    for part in spec['path'][1:]: patch['value'] = patch['value'][part]
                repairs.append(patch)
            value = {'repairs': repairs}
        else: value = bad
        return _raw(prepared, model=profile.model, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = LiveModelClient(db, _profile(), budget_microusd=200_000)
    try:
        with execution_scope(db, kind='fixture', budget_microusd=200_000, config={}):
            _job(db, 'shape-original')
            if role in {'research_reviewer', 'research_arbiter'}:
                db.conn.execute("UPDATE jobs SET payload=? WHERE job_id='shape-original'",
                                (json.dumps({'reviewer_id': 'independent-fixture'}),))
                db.conn.commit()
            result = client.complete_json('Original independent task.', '{}', job_id='shape-original',
                                          kind=role, output_contract=contract)
            original = client.last_call_id
            before = deepcopy(OperationService(db.conn).get(original))
            assert result == good
            assert consumed_output_receipt(db.conn, original)['result'] == result
            if fault == 'extra':
                from edara.framework.execution.shape_recovery import preview
                current = preview(db.conn,original)
                if len(sent)==1:
                    assert current is None
                else:
                    # These generic role fixtures deliberately have no native
                    # ReviewPacket; their verified field repair remains visible.
                    assert current['status']=='corrected_pending_consumer'
            assert client.complete_json('Original independent task.', '{}', job_id='shape-original',
                                        kind=role, output_contract=contract) == result
            after = OperationService(db.conn).get(original)
            assert after['raw'] == before['raw'] and after['attempts'] == before['attempts']
            assert 1 <= len(sent) <= 2
            if len(sent) == 2:
                assert 'original_output' not in sent[1] and 'previous_output' not in sent[1]
                assert good['reason'] not in json.dumps(sent[1])
    finally:
        db.close()


@pytest.mark.parametrize('constraint', ['minItems', 'contains', 'nonempty_enum', 'prefixItems'])
def test_empty_collection_projection_cannot_remove_required_or_possible_evidence(constraint):
    from edara.framework.execution.output_projection import recover_projection
    items = {'type': 'array', 'items': {'enum': []}}
    raw = {'verdict': 'insufficient', 'refs': ['foreign']}
    if constraint == 'minItems': items['minItems'] = 1
    if constraint == 'contains': items['contains'] = {'const': 'required'}
    if constraint == 'nonempty_enum': items['items'] = {'enum': ['known']}
    if constraint == 'prefixItems': items['prefixItems'] = [{'const': 'first'}]
    contract = OutputContract(role='policy_evidence_assessment', semantic_validator='fixture/v1', schema={
        'type': 'object', 'properties': {'verdict': {'enum': ['insufficient']}, 'refs': items},
        'required': ['verdict', 'refs']})
    request = {'user': '{}', 'output_contract': contract.model_dump(mode='json', by_alias=True)}
    assert recover_projection(raw, contract, request) is None
    assert raw['refs'] == ['foreign']


def test_exhausted_empty_collection_repairs_reuse_raw_without_resetting_slots(tmp_path, monkeypatch):
    from edara.framework.execution import shape_recovery, output_diagnostics
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.correction import consumed_output_receipt, _history
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.db import Database
    from edara.framework.p1a.client import LiveModelClient
    from tests.framework.test_execution_operations import _job, _raw
    from tests.framework.test_p1a_live_ledger import _profile
    db = Database(tmp_path/'research.db'); sent = []
    contract = OutputContract(role='topic_core_exploration', semantic_validator='fixture/v1', schema={
        'type': 'object', 'properties': {'verdict': {'enum': ['needs_more']},
            'reason': {'type': 'string'}, 'read_refs': {'type': 'array', 'items': {'enum': []}}},
        'required': ['verdict', 'reason', 'read_refs']})
    bad = {'verdict': 'needs_more', 'reason': 'Independent evidence is absent.', 'read_refs': ['failed-read']}
    async def send(prepared, profile):
        packet = json.loads(prepared.body['messages'][-1]['content']); sent.append(packet)
        value = {'repairs': [{'field': '/read_refs/0', 'operation': 'set', 'value': ''}]} if packet.get('mode') else bad
        return _raw(prepared, model=profile.model, content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    material = shape_recovery.repair_material
    try:
        with execution_scope(db, kind='fixture', budget_microusd=200_000, config={}):
            _job(db, 'empty-original'); client = LiveModelClient(db, _profile(), budget_microusd=200_000)
            with monkeypatch.context() as old:
                old.setattr(output_diagnostics, 'project_empty_collections', lambda value, contract: (value, []))
                old.setattr(shape_recovery, 'PROTOCOL', shape_recovery.LEGACY_PROTOCOL)
                old.setattr(shape_recovery, 'repair_material', lambda *a, **kw: material(*a,
                    collection_repair=False, protocol=shape_recovery.LEGACY_PROTOCOL))
                with pytest.raises(OutputIssue, match='exhausted'):
                    client.complete_json('Independent task', '{}', job_id='empty-original',
                        kind=contract.role, output_contract=contract)
            original = client.last_call_id; operations = OperationService(db.conn)
            before = operations.get(original); budget = RuntimeService(db.conn).budget()
            history = _history(db.conn, original)
            assert len(history) == 2 and len(sent) == 3
            for child in db.fetchall("SELECT operation_id FROM execution_operations WHERE operation_id!=?", (original,)):
                operation = operations.get(child['operation_id'])
                assert shape_recovery.validate_request(db.conn, operation['job_id'], operation['request'])
            monkeypatch.delenv('DEEPSEEK_API_KEY')
            resumed = LiveModelClient(db, _profile(), budget_microusd=0)
            expected = {**bad, 'read_refs': []}
            assert resumed.complete_json('Independent task', '{}', job_id='empty-original',
                kind=contract.role, output_contract=contract) == expected
            receipt = consumed_output_receipt(db.conn, original)
            assert receipt['result'] == expected
            assert receipt['metadata']['unconsumed_collection_members'][0]['value'] == ['failed-read']
            assert _history(db.conn, original) == history and len(sent) == 3
            assert RuntimeService(db.conn).budget() == budget
            after = operations.get(original)
            for key in ('request', 'raw', 'attempts', 'original_processing'):
                assert after[key] == before[key]
    finally:
        db.close()


from tests.framework.test_research_versions import research

@pytest.mark.parametrize('same_target',[True,False])
def test_concurrent_query_reservations_share_core_and_stage_allowances(research,monkeypatch,same_target):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from edara.framework.p1a.db import Database
    from edara.framework.policy import atom_evidence, research_scope
    from tests.framework.test_atom_evidence import target
    db,_,_=research
    atom_evidence.initialize(db.conn)
    selected=[target(db,atom_id='e1',max_queries=8),target(db,atom_id='e1' if same_target else 'e2',max_queries=8)]
    monkeypatch.setattr(research_scope,'current',lambda *a,**k:focused())
    stage=research_scope.stage_usage
    monkeypatch.setattr(research_scope,'stage_usage',lambda conn,**kw:{**stage(conn,**kw),'queries':116+stage(conn,**kw)['queries']})
    barrier=Barrier(2)
    def worker(index):
        local=Database(db.path)
        try:
            barrier.wait(timeout=5)
            try:
                result=atom_evidence.begin_round(local.conn,selected[index],'worker-'+str(index),['query']*4)
                assert atom_evidence.begin_round(local.conn,selected[index],'worker-'+str(index),['query']*4)==result
                return 'reserved'
            except FrameworkError as error:return error.code
        finally:local.close()
    with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(worker,range(2)))
    assert outcomes.count('reserved')==1
    assert db.fetchone('SELECT SUM(query_count) n FROM policy_evidence_rounds')['n']==4
    assert db.fetchone('SELECT COUNT(*) n FROM policy_evidence_rounds')['n']==1


def test_failures_keep_task_identity_and_counter_across_steps_and_restart(tmp_path):
    from edara.framework.p1a.db import Database
    from edara.framework.execution.context import execution_scope,job_scope
    from edara.framework.policy.failure_recovery import capture,blocked,current
    from edara.framework.policy.entrypoints import start_job
    db=Database(tmp_path/'research.db')
    view={'topic_core':{'round_id':'r','core_set_id':'c'},'evidence_bindings':{'atom':'same-source'}}
    decision={'action':'seek_evidence','target':'atom'}
    with execution_scope(db,kind='fixture',config={},budget_microusd=100000):
        for number in (1,2,3):
            # Reservations change counters, not the scientific material or the
            # fault's allowance. Batch capture happens after reserving queries.
            view['core_evidence_budget']={'usage':{'atom':{'queries':number}}}
            job=start_job(db,kind='fixture_task',phase='research',payload={'step':number})
            error=FrameworkError('a-different-message-'+str(number),'Invalid task field '+str(number))
            error.diagnostics={'classification':'task_contract'}
            with job_scope(db,job):
                value=capture(db.conn,decision,view,error,job_id=job,step_id='step-'+str(number))
                assert capture(db.conn,decision,view,error,job_id=job,step_id='step-'+str(number))==value
            assert value['model_rounds_used']==min(number,2)
        assert value['next_action']=='isolate_and_replan'
    db.close();db=Database(tmp_path/'research.db')
    projected={**view,'task_failures':current(db.conn,view)}
    assert blocked(projected,'seek_evidence',None,['atom'])
    assert not blocked(projected,'seek_evidence',None,['independent-atom'])
    assert not current(db.conn,{**view,'evidence_bindings':{'atom':'changed-source'}})
    db.close()


@pytest.mark.parametrize('protocol', ['mainline-task/v1', 'mainline-task/v2', 'mainline-task/v3'])
def test_menu_and_compiler_report_combined_frozen_target_defects(research, protocol):
    from jsonschema import Draft202012Validator
    from tests.framework.test_policy_offers import view
    from tests.framework.test_atom_evidence_sources import _target
    from edara.framework.policy.atom_evidence import atom_binding
    from edara.framework.policy.offers import offers_from_view,offer_to_decision
    db,_,_=research;observation=view(research);target=_target(db)
    observation.update(task_constraint_protocol=protocol,research_scope=focused(),
        atom_evidence_targets=[atom_binding(db.conn,'e1')],atom_evidence_limits=target['limits'],
        atom_evidence_needs=[{'need_id':target['need_id'],'target':target,'stop_reason':None}],
        core_evidence_budget={'stage':{'queries':44},'usage':{'e1':dict(queries=4,rounds=1,evaluations=1,latest_verdict='needs_more')}})
    offer=next(o for o in offers_from_view(observation) if o.operation=='atom_evidence_batch')
    alias=next(k for k,v in offer.catalog.items() if v['id']=='e1')
    member={'target_ref':alias,'problem_refs':[],'queries':['bounded query']*4,'max_results':2,'requested_need':'support',
            'approach':'Read exact mechanism','expected_information':'Bounded measurement'}
    task={'members':[member]}
    assert Draft202012Validator(offer.task_schema).is_valid(task)
    selection={'offer_id':offer.offer_id,'reason':'Continue frozen need','research_task':task}
    decision=offer_to_decision(offer,selection)
    assert decision.parameters['members'][0]['evidence_target']==target
    member.update(queries=['query']*5,max_results=11,search_scope='Different frozen scope')
    with pytest.raises(FrameworkError) as caught:offer_to_decision(offer,selection)
    paths={f['field_path'] for f in caught.value.diagnostics['failures']}
    assert paths=={'research_task.members.0.queries','research_task.members.0.max_results','research_task.members.0.search_scope'}


def test_single_need_menu_compiler_and_dispatch_share_remaining_allowance(research):
    from edara.framework.execution.context import execution_scope
    from edara.framework.policy import atom_evidence
    from edara.framework.policy.offers import offers_from_view,offer_to_decision
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.dispatch import Dispatcher
    from tests.framework.test_policy_offers import view
    from tests.framework.test_atom_evidence_sources import _target
    db,_,_=research;target=_target(db,max_queries=8)
    atom_evidence.begin_round(db.conn,target,'first-round',['query']*6)
    atom_evidence.finish_round(db.conn,target,'first-round',{'status':'done','cards':[]})
    observation=view(research)
    observation.update(atom_evidence_targets=[atom_evidence.atom_binding(db.conn,'e1')],
        atom_evidence_limits=target['limits'],atom_evidence_needs=[atom_evidence.need_state(db.conn,target)])
    offer=next(o for o in offers_from_view(observation) if o.operation=='atom_evidence' and o.parameters.get('evidence_target'))
    assert offer.parameters['query_contract']['max_queries']==2
    selection={'offer_id':offer.offer_id,'reason':'Continue exact need','research_task':{
        'queries':['one','two'],'max_results':2,'requested_need':target['requested_need'],
        'problem_refs':[],'approach':'Bounded exact measurement','expected_information':'Related evidence'}}
    decision=offer_to_decision(offer,selection)
    with execution_scope(db,kind='fixture',config={'mode':'fake','atom_evidence_limits':target['limits']},budget_microusd=100000):
        actions=ResearchActions(Dispatcher(db.path.parent,mode='fake',scout_search=object()),db)
        assert actions._search_configuration(decision.model_dump(mode='json'))[1]==['one','two']
        atom_evidence.begin_round(db.conn,target,'second-round',['one','two'])
    selection['research_task']['queries'].append('exceeds remaining')
    with pytest.raises(FrameworkError):offer_to_decision(offer,selection)


def test_historical_short_search_can_reach_evaluation_without_resetting_usage(research, monkeypatch):
    from edara.framework.policy import atom_evidence, research_scope
    from edara.framework.policy.offers import offers_from_view, offer_to_decision
    from tests.framework.test_policy_offers import view
    from tests.framework.test_atom_evidence_sources import _target
    db, _, _ = research
    target = _target(db, max_queries=8)
    atom_evidence.begin_round(db.conn, target, 'legacy-short-round', ['one', 'two', 'three'])
    atom_evidence.finish_round(db.conn, target, 'legacy-short-round', {'status': 'done', 'cards': []})
    saved = dict(db.fetchone('SELECT * FROM policy_evidence_rounds WHERE job_id=?', ('legacy-short-round',)))
    monkeypatch.setattr(research_scope, 'current', lambda *a, **kw: focused())
    assert not research_scope.evaluation_allowed(db.conn, 'e1')
    observation = view(research)
    observation.update(research_scope=focused(), atom_evidence_targets=[atom_evidence.atom_binding(db.conn, 'e1')],
        atom_evidence_limits=target['limits'], atom_evidence_needs=[atom_evidence.need_state(db.conn, target)],
        core_evidence_budget={'stage': research_scope.stage_usage(db.conn),
            'usage': {'e1': research_scope.core_usage(db.conn, 'e1')}})
    offer = next(o for o in offers_from_view(observation) if o.operation == 'atom_evidence_batch')
    alias = next(k for k, v in offer.catalog.items() if v['id'] == 'e1')
    decision = offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': 'Complete the initial exploration minimum',
        'research_task': {'members': [{'target_ref': alias, 'problem_refs': [], 'queries': ['four'],
            'max_results': 2, 'requested_need': target['requested_need'],
            'approach': 'Complete the initial search coverage', 'expected_information': 'Independent evidence'}]}})
    member = decision.parameters['members'][0]
    atom_evidence.begin_round(db.conn, member['evidence_target'], 'complete-minimum', member['queries'])
    atom_evidence.finish_round(db.conn, target, 'complete-minimum', {'status': 'done', 'cards': []})
    assert research_scope.evaluation_allowed(db.conn, 'e1')
    assert research_scope.core_usage(db.conn, 'e1')['queries'] == 4
    assert research_scope.core_usage(db.conn, 'e1')['rounds'] == 2
    assert not research_scope.search_allowed(db.conn, 'e1')
    assert dict(db.fetchone('SELECT * FROM policy_evidence_rounds WHERE job_id=?', ('legacy-short-round',))) == saved



def test_correction_does_not_get_fresh_slots_after_fault_replanning(tmp_path,monkeypatch):
    from edara.framework.p1a.db import Database,now
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.execution.context import execution_scope,job_scope
    from edara.framework.policy.db import ensure_schema
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.policy.failure_recovery import capture
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    db=Database(tmp_path/'research.db');ensure_schema(db)
    view={'topic_core':{'round_id':'r','core_set_id':'c'}}
    decision={'action':'assess_evidence','target':'same-task'}
    bad={'verdict':'insufficient'}
    schema={'type':'object','properties':{'verdict':{'enum':['insufficient']},'reason':{'type':'string'}},'required':['verdict','reason']}
    contract=OutputContract(role='policy_evidence_assessment',schema=schema,semantic_validator='test/v1')
    sent=[]
    async def send(prepared,profile):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        # A failed repair consumes the last shared turn. No third generation.
        return _raw(prepared,model=profile.model,content=json.dumps(bad))
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    with execution_scope(db,kind='fixture',config={},budget_microusd=100000):
        first=start_job(db,kind='fixture',phase='research',payload={'step':1})
        error=OutputIssue('First malformed task',classification='schema')
        with job_scope(db,first):
            failure=capture(db.conn,decision,view,error,job_id=first)
        assert failure['model_rounds_used']==1
        second=start_job(db,kind='fixture',phase='research',payload={'step':2})
        db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,observation_json,action,decision_json,status,created_at,action_job_id) VALUES('second','fixture',2,'second','fixture',?,'assess_evidence',?,'running',?,?)",
                   (json.dumps(view),json.dumps(decision),now(),second));db.conn.commit()
        client=LiveModelClient(db,_profile(),budget_microusd=100000)
        with job_scope(db,second):
            with pytest.raises(FrameworkError,match='both correction/replanning'):
                client.complete_json('Frozen independent task','{}',job_id=second,kind='policy_evidence_assessment',output_contract=contract)
        assert len(sent)==2
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")['n']==1
    db.close()



def test_frozen_machine_field_is_optional_on_wire_but_explicit_in_receipt():
    from edara.framework.execution.output_contract import decode_output
    from edara.framework.execution.output_wire import wire_schema
    contract=OutputContract(role='topic_core_exploration',semantic_validator='fixture/v1',
        schema={'type':'object','properties':{'atom_id':{'type':'string','const':'frozen-target'},
            'verdict':{'enum':['needs_more','gap']}},'required':['atom_id','verdict']},
        representation_rules=['unknown_top_level_null','frozen_constant_fields'])
    raw={'verdict':'needs_more'}
    value=decode_output(raw,contract)
    assert wire_schema(contract.model_dump(mode='json',by_alias=True))['required']==['verdict']
    assert value['payload']=={'atom_id':'frozen-target','verdict':'needs_more'}
    assert value['metadata']['system_bindings'][0]['rule']=='frozen_constant_field'
    assert raw=={'verdict':'needs_more'}
    with pytest.raises(OutputIssue):decode_output({'atom_id':'foreign','verdict':'gap'},contract)


def test_same_audit_recovery_does_not_count_its_paid_correction_twice(tmp_path,monkeypatch):
    from edara.framework.p1a.db import Database,now
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.execution.context import execution_scope,job_scope
    from edara.framework.execution.service import RuntimeService
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.db import ensure_schema
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.policy.failure_recovery import capture,correction_allowance
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    db=Database(tmp_path/'research.db');ensure_schema(db)
    view={'topic_core':{'round_id':'r','core_set_id':'c'}};decision={'action':'assess_evidence','target':'task'}
    async def send(prepared,profile):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        answer=({'repairs':[{'field':'/reason','operation':'set','value':'Preserve the independent negative judgment.'}]}
                if packet.get('correction_number') else {'verdict':'insufficient'})
        return _raw(prepared,model=profile.model,content=json.dumps(answer))
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    contract=OutputContract(role='policy_evidence_assessment',semantic_validator='fixture/v1',schema={
        'type':'object','properties':{'verdict':{'enum':['insufficient']},'reason':{'type':'string'}},'required':['verdict','reason']})
    with execution_scope(db,kind='fixture',config={},budget_microusd=100000) as execution:
        job=start_job(db,kind='audit',phase='research',payload={})
        db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,observation_json,action,decision_json,status,created_at,audit_job_id) VALUES('audit-step','fixture',1,'audit-step','fixture',?,'assess_evidence',?,'running',?,?)",
                   (json.dumps(view),json.dumps(decision),now(),job));db.conn.commit()
        with job_scope(db,job):
            LiveModelClient(db,_profile(),budget_microusd=100000).complete_json('Frozen reviewer','{}',job_id=job,
                kind='policy_evidence_assessment',output_contract=contract)
            first=capture(db.conn,decision,view,RuntimeError('local consumer'),job_id=job,step_id='audit-step',phase='audit')
            receipt={'recovery_kind':'task_failure','prior_failure':{'step':{'audit_job_id':job}}}
            RuntimeService(db.conn)._receipt('offline-authorized-repair',receipt,'policy_technical_recovery',execution['execution_id'],receipt)
            second=capture(db.conn,decision,view,RuntimeError('another local consumer'),job_id=job,step_id='audit-step',phase='audit')
        operation=db.fetchone('SELECT operation_id FROM execution_operations WHERE job_id=?',(job,))
        assert first['model_rounds_used']==second['model_rounds_used']==1
        assert correction_allowance(db.conn,OperationService(db.conn).get(operation['operation_id']))==1
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")['n']==1
    db.close()


def test_batch_unknown_fault_isolated_and_successes_reused_after_restart(research,monkeypatch):
    from collections import Counter
    from edara.framework.execution.context import execution_scope,job_scope
    from edara.framework.policy import atom_evidence
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.policy.failure_recovery import history
    db,_,_=research;calls=Counter()
    def member_run(actions,decision,job):
        atom=decision['parameters']['evidence_target']['atom_id'];calls[atom]+=1
        if atom=='e1':
            start_job(actions.db,kind='unfinished-consumer',phase='fixture',payload={'source':atom})
            raise RuntimeError('Unregistered local consumer failure')
        return {'status':'done','scientific_acceptance':False,'new_fact_count':0}
    monkeypatch.setattr(atom_evidence,'run',member_run)
    actions=ResearchActions(Dispatcher(db.path.parent,mode='fake'),db)
    decision={'action':'seek_evidence','parameters':{'members':[{
        'evidence_target':{'atom_id':atom},'queries':['frozen query'],'max_results':2} for atom in ('e1','e2')]}}
    with execution_scope(db,kind='batch-fault',config={'mode':'fake'},budget_microusd=100000):
        parent=start_job(db,kind='batch-fault',phase='fixture',payload=decision)
        with job_scope(db,parent):
            first=atom_evidence.run_batch(actions,decision,parent)
            saved=[dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE kind='atom_evidence_batch_item' ORDER BY rowid")]
            failures=history(db.conn)
            assert atom_evidence.run_batch(actions,decision,parent)==first
            assert [dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE kind='atom_evidence_batch_item' ORDER BY rowid")]==saved
            assert history(db.conn)==failures
    assert first['status']=='partial' and calls=={'e1':1,'e2':1}
    assert {m['status'] for m in first['members']}=={'done','isolated'}
    assert len(failures)==1 and failures[0]['category']=='engineering'
    assert failures[0]['user_material_required'] is False
    from edara.framework.policy.failure_recovery import isolated_branch
    child=db.fetchone("SELECT job_id,status FROM jobs WHERE kind='unfinished-consumer'")
    assert child['status']=='blocked' and isolated_branch(db.conn,child['job_id'])


def test_unknown_local_fault_has_receipt_bound_resume_without_reset(research,monkeypatch):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.policy.technical_recovery import preview,apply
    from edara.framework.execution.service import RuntimeService
    from edara.framework.research.fake import FakeStageClient
    from tests.framework.test_policy_research_loop import ObservingPolicy,TracingDispatcher,decision_for
    from tests.framework.policy_test_control import ControlledPolicyLoop
    db,_,contract=research
    science=PolicyScienceService(db.conn);science.initialize();science.ensure_mandate(contract['version_id'])
    science.register_problem('topic',{'criterion':'grounding','stage':'idea','rq_id':'rq-1','required_action':'assess_evidence'})
    class Assessor(FakeStageClient):
        def response(self,packet):
            return {'assessments':[{'problem_id':p,'verdict':'insufficient','evidence_refs':[],
                'reason':'A preserved negative assessment requires further independent material','limitations':[]}
                for p in packet['task']['problem_ids']]}
    policy=ObservingPolicy(lambda obs:decision_for(obs,'assess_evidence',
        problem_ids=[p['problem_id'] for p in obs['problems']],evidence_refs=['e1']))
    dispatcher=TracingDispatcher(db.path.parent,mode='fake',evidence_assessor=Assessor(db))
    loop=ControlledPolicyLoop(db.path.parent,policy,dispatcher,mode='fake',execute=True,max_steps=1,budget_microusd=100000,audit_model=policy)
    with monkeypatch.context() as fault:
        def broken(*args):
            from edara.framework.policy.entrypoints import start_job, finish_job
            child = start_job(db,kind='partial-source',phase='fixture',payload={'source':'recorded'})
            finish_job(db,child,status='partial',result={'status':'partial','successful_source':'preserved','failed_source':'unavailable'})
            raise RuntimeError('An unregistered local program defect')
        fault.setattr(ResearchActions,'_assess_evidence',broken)
        result=loop.run()
    # Independent source work remains; the finite fixture issues a real pause.
    assert result['status'] in {'paused','waiting_engineering'},result.get('error')
    assert db.fetchone("SELECT COUNT(*) n FROM policy_steps WHERE status='isolated'")['n']==1
    rt=RuntimeService(db.conn);state=rt.get_execution(loop.execution_id)
    before=[dict(r) for r in db.fetchall("SELECT * FROM execution_commands WHERE kind='task_failure'")]
    partials=[dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE kind='partial-source'")]
    assert len(partials)==1 and partials[0]['status']=='partial'
    view=preview(db.conn,loop.execution_id)
    assert view['applicable'],view
    assert view['recovery_kind']=='task_failure' and view['reset_recovery_count'] is False
    args=dict(expected_preview_id=view['preview_id'],expected_control_revision=state['control_revision'],
              idempotency_key='repair-local-defect',reason='Offline verified engineering fix')
    receipt=apply(db.conn,loop.execution_id,**args)
    assert apply(db.conn,loop.execution_id,**args)==receipt
    assert [dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE kind='partial-source'")]==partials
    rt.control(loop.execution_id,'resume',expected_control_revision=receipt['control_revision'],idempotency_key='resume-local-defect')
    resumed=ControlledPolicyLoop(db.path.parent,policy,dispatcher,mode='fake',execute=True,max_steps=1,
        budget_microusd=100000,audit_model=policy,config=state['config'],run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
    assert resumed['status']=='paused',resumed.get('error')
    step=db.fetchone('SELECT * FROM policy_steps WHERE step_id=?',(receipt['step_id'],))
    assert step['status']=='done' and json.loads(step['result_json'])['assessments'][0]['verdict']=='insufficient'
    assert [dict(r) for r in db.fetchall("SELECT * FROM execution_commands WHERE kind='task_failure'")]==before
    assert [dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE kind='partial-source'")]==partials


def test_partial_fields_survive_pause_and_reopen_without_new_slots(tmp_path,monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService,RuntimeControlError
    from edara.framework.execution.correction import consumed_output_receipt
    from edara.framework.execution import correction
    from edara.framework.p1a.db import Database
    from edara.framework.p1a.client import LiveModelClient
    from tests.framework.test_execution_operations import _job,_raw
    from tests.framework.test_p1a_live_ledger import _profile
    db=Database(tmp_path/'research.db');sent=[]
    contract=OutputContract(role='research_reviewer',semantic_validator='fixture/v1',schema={
        'type':'object','properties':{'verdict':{'enum':['insufficient']},'reason':{'type':'string'},
            'evidence_refs':{'type':'array','items':{'enum':['e1']}}},'required':['verdict','reason','evidence_refs']})
    async def send(prepared,profile):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        if packet.get('correction_number')==1:
            value={'repairs':[{'field':'/reason','operation':'set','value':'Preserved independent negative explanation'},
                              {'field':'/evidence_refs','operation':'set','value':'wrong-type'}]}
        elif packet.get('correction_number')==2:
            assert [s['field'] for s in packet['repair_specification']]==['/evidence_refs']
            value={'repairs':[{'field':'/evidence_refs','operation':'set','value':['e1']}]}
        else:value={'verdict':'insufficient'}
        return _raw(prepared,model=profile.model,content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    config={'profile':_profile().model_dump(mode='json')}
    client=LiveModelClient(db,_profile(),budget_microusd=100000);child=correction._child
    def pause_second(conn,origin,number,material,job):
        if number==2:
            service=RuntimeService(conn);state=service.get_execution(origin['execution_id'])
            service.control(origin['execution_id'],'pause',expected_control_revision=state['control_revision'],idempotency_key='pause-second')
            raise RuntimeControlError('runtime_paused','Pause before remaining field')
        return child(conn,origin,number,material,job)
    with pytest.raises(RuntimeControlError),monkeypatch.context() as paused:
        paused.setattr(correction,'_child',pause_second)
        with execution_scope(db,kind='fixture',config=config,budget_microusd=100000) as execution:
            _job(db,'original-review')
            db.execute("UPDATE jobs SET payload=? WHERE job_id='original-review'",(json.dumps({'reviewer_id':'independent-fixture'}),));db.conn.commit()
            client.complete_json('Frozen independent packet','{}',job_id='original-review',kind='research_reviewer',output_contract=contract)
    assert len(sent)==2
    origin=client.last_call_id
    history=[dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')]
    db.close();db=Database(tmp_path/'research.db');service=RuntimeService(db.conn)
    state=service.get_execution(execution['execution_id'])
    service.control(execution['execution_id'],'resume',expected_control_revision=state['control_revision'],idempotency_key='resume-fields')
    client=LiveModelClient(db,_profile(),budget_microusd=100000)
    with execution_scope(db,kind='fixture',config=config,budget_microusd=100000,execution_id=execution['execution_id']):
        value=client.complete_json('Frozen independent packet','{}',job_id='original-review',kind='research_reviewer',output_contract=contract)
        assert value['verdict']=='insufficient' and value['reason']=='Preserved independent negative explanation'
        assert consumed_output_receipt(db.conn,origin)['result']==value
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")['n']==2
    assert len(sent)==3 and [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses ORDER BY rowid')][:len(history)]==history
    db.close()


def test_generic_field_repair_respects_original_action_budget(tmp_path,monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.db import Database
    from edara.framework.p1a.client import LiveModelClient
    from tests.framework.test_execution_operations import _job,_raw
    from tests.framework.test_p1a_live_ledger import _profile
    db=Database(tmp_path/'research.db');sent=[]
    contract=OutputContract(role='policy_evidence_assessment',semantic_validator='fixture/v1',schema={
        'type':'object','properties':{'reason':{'type':'string'}},'required':['reason']})
    async def send(prepared,profile):
        sent.append(prepared);return _raw(prepared,model=profile.model,content='{}')
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    client=LiveModelClient(db,_profile(),budget_microusd=100000)
    with execution_scope(db,kind='fixture',config={},budget_microusd=100000) as execution:
        _job(db,'budget-original')
        prepared=client.prepare_json('Original task','{}',kind='policy_evidence_assessment',output_contract=contract)
        RuntimeService(db.conn).bind_job('budget-original',execution['execution_id'],action_budget_microusd=prepared.quote.cost_bound_microusd)
        with pytest.raises(FrameworkError) as failure:
            client.complete_json('Original task','{}',job_id='budget-original',kind='policy_evidence_assessment',output_contract=contract)
        assert failure.value.code=='budget_exceeded'
        assert len(sent)==1 and RuntimeService(db.conn).budget()['settled_cost_microusd']>0
    db.close()
