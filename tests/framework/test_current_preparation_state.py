"""Current Plan facts win over historical prose without rewriting old requests."""
from copy import deepcopy
import json
import sqlite3

from edara.framework.execution.store import canonical
from edara.framework.policy.current_state import enrich, scoped_pending, wire_view, _focus_origin, author_feedback, problem_ids_for_criteria
from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection
from edara.framework.policy.research_observation import scientific_binding
from edara.framework.research.obligations import plan_requirements


def view():
    requirement={'requirement_id':'original','text':'Define scoring and verify it before execution.',
                 'source_ref':'review-original','required_by':'plan_to_execution'}
    plan={'version_id':'plan-v2','artifact_id':'plan','kind':'experiment_plan','revision_number':2,
        'dependencies':[{'version_id':'proposal-v1'}], 'requirements':[requirement],
        'payload':{'design_contract':'plan-design/v1','requirement_interpretations':[{
            'requirement_id':'original','reason':'Separate the original design and preparation portions.',
            'parts':[{'verification_stage':'design','text':'Define scoring.'},
                     {'verification_stage':'preparation','text':'Verify scoring before execution.'}]}]}}
    child=plan_requirements(plan)['design_requirements'][0]['requirement_id']
    plan['eligibility']={'qualification':'eligible','review_completed':True,'review_bundle_id':'review-v2',
        'blocking_reasons':[], 'requirement_applicability':[{'criterion':'requirement:'+child,'status':'satisfied'}]}
    return {'mandate':{'preparation_plan_version_id':'plan-v1','target_stage':'experiment_plan'},
        'research':{'artifacts':[plan,
            {'version_id':'proposal-v1','artifact_id':'proposal','kind':'proposal','payload':{},'dependencies':[{'version_id':'method-v1'}]},
            {'version_id':'method-v1','artifact_id':'method','kind':'method','payload':{},'dependencies':[{'version_id':'idea-v2'}]},
            {'version_id':'idea-v2','artifact_id':'idea','kind':'idea','payload':{},'dependencies':[]}],
            'topic_contract':{'payload':{'questions':[]}}},
        'focus':{'version_id':'plan-v2','revision':9,'reason':'STALE FOCUS: current scoring is blocked'},
        'problems':[
            {'problem_id':'goal','family_id':'topic','stage':'idea','criterion':'rq:rq-1','rq_id':'rq-1',
             'question':'Research the declared question.','status':'unresolved','required_action':'investigate'},
            {'problem_id':'old-requirement','family_id':'family','stage':'experiment_plan','criterion':'requirement:original',
             'status':'awaiting_review','applicability':'awaiting_review','required_action':'resolve',
             'feedback':[{'source_version':'plan-v1','target_version':'plan-v2','source_review':'review-v1','passed':True}]},
            {'problem_id':'resolved','family_id':'family','stage':'experiment_plan','criterion':'experimental_design',
             'status':'resolved','applicability':'resolved','required_action':'resolve'}],
        'preparation_tasks':[{'task_id':'old-task','plan_version_id':'plan-v1','execution_id':'execution',
             'state':'waiting','effective_state':'superseded','wait_reason':'design',
             'outcome':{'status':'needs_design','reason':'STALE TASK: change the scoring'}}],
        'preparation_design_tasks':[],
        'technical_pending':[{'version_id':'idea-v1','status':'pending','required_action':'recover_original_review_operation'}],
        'output_pending':[],
        'runtime':{'executions':[{'execution_id':'execution','status':'running','budget':{'unknown_hold_microusd':12,'blocked':True}}]},
        'budget':{'remaining_microusd':300,'unknown_hold_microusd':12},
        'strategy_windows':[{'window_id':'window','family_id':'family','closed':False,'no_progress_streak':2,
                             'strategy':{'mechanism':'STALE STRATEGY: scoring remains blocked'}}],
        'outcomes':[{'step_id':'old-step','status':'done','reason':'STALE OUTCOME: scoring incomplete'}],
        'recent_steps':[{'step_id':'old-step','action':'author_artifact','status':'done',
                         'result_json':json.dumps({'reason':'STALE RESULT: scoring remains incomplete'})}]}


def test_current_task_aggregates_derived_design_without_claiming_preparation_done():
    original=view(); before=deepcopy(original)
    current=enrich(None,original,execution_id='execution')
    assert original==before
    task=current['current_task']; state=task['requirements'][0]
    assert task['plan_version_id']=='plan-v2' and task['qualification']['qualification']=='eligible'
    assert state['original_requirement_id']=='original' and state['design_status']=='satisfied'
    assert state['preparation_status']=='pending' and not state['blocking_current']
    assert state['review_bundle_id']=='review-v2'
    assert not task['current_findings']
    assert task['research_goals'][0]['design_defect'] is False
    assert current['technical_pending']==[] and current['historical_pending'][0]['identity']=='idea-v1'
    assert current['budget']==original['budget'] and current['runtime']==original['runtime']
    assert scientific_binding(current)==scientific_binding(original)
    assert current['binding_focus']==original['focus']


def test_new_wire_has_one_current_story_and_old_history_remains_retrievable():
    current=enrich(None,view(),execution_id='execution')
    output=wire_view(current)
    text=canonical(output)
    assert 'STALE FOCUS' not in text and 'STALE TASK' not in text
    assert 'STALE STRATEGY' not in text and 'STALE OUTCOME' not in text and 'STALE RESULT' not in text
    assert output['focus']=={'version_id':'plan-v2','revision':9,'meaning':'current_work_object'}
    assert output['preparation_tasks']==[] and output['problems']==[]
    assert output['research_goals'][0]['problem_id']=='goal'
    assert {h['kind'] for h in output['historical_context']} >= {'focus_origin','preparation_history','problem_history'}
    assert output['strategy_windows'][0]['no_progress_streak']==2
    packet=selection_packet([],current)
    assert packet['packet_version']=='policy-selection-packet/v5'
    assert packet['observation']['current_task']['requirements'][0]['preparation_status']=='pending'
    assert packet['observation']['research_goals'][0]['problem_id']=='goal'
    assert 'STALE ' not in canonical(packet)
    assert 'binding_focus' not in canonical(packet)


def test_binding_focus_stays_private_and_tracks_real_focus_changes():
    original=view()
    current=enrich(None,original,execution_id='execution')
    repeated=enrich(None,current,execution_id='execution')
    assert scientific_binding(repeated)==scientific_binding(original)
    assert 'binding_focus' not in canonical(wire_view(repeated))
    changed=deepcopy(original);changed['focus']['revision']+=1
    changed['focus']['reason']='A separately recorded actual focus change'
    assert scientific_binding(enrich(None,changed,execution_id='execution'))!=scientific_binding(original)


def test_related_pending_and_unknown_attribution_are_not_hidden():
    original=view()
    original['technical_pending'] += [{'version_id':'idea-v2','status':'pending'}, {'status':'unknown'}]
    original['output_pending']=[{'operation_id':'current','decision':{'target_version':'plan-v2'},'status':'blocked'},
        {'operation_id':'older','decision':{'target_version':'plan-v1'},'status':'blocked'}]
    result=scoped_pending(original,target_version='plan-v2',execution_id='execution')
    assert [p.get('version_id') for p in result['technical_pending']]==['idea-v2',None]
    assert [p['operation_id'] for p in result['output_pending']]==['current']
    assert len(result['historical_pending'])==2
    original['current_task']={'plan_version_id':'plan-v2','dependency_version_ids':['proposal-v1','method-v1','idea-v2'],
                              'related_job_ids':['origin-author']}
    original['output_pending'][1]['action_job_id']='origin-author'
    result=scoped_pending(original,target_version='plan-v2',execution_id='execution')
    assert {p['operation_id'] for p in result['output_pending']}=={'current','older'}
    dependency=view();dependency['research']['artifacts'][2]['job_id']='dependency-author'
    dependency['output_pending']=[{'operation_id':'dependency-receipt','action_job_id':'dependency-author',
                                  'decision':{'target_version':'method-older'},'status':'ready'}]
    refreshed=enrich(None,dependency,execution_id='execution')
    assert refreshed['output_pending'][0]['operation_id']=='dependency-receipt'


def test_derived_current_failure_remains_a_current_blocker():
    original=view(); plan=original['research']['artifacts'][0]
    criterion=plan['eligibility']['requirement_applicability'][0]['criterion']
    plan['eligibility'].update(qualification='ineligible',blocking_reasons=[criterion])
    plan['eligibility']['requirement_applicability'][0]['status']='open'
    current=wire_view(enrich(None,original,execution_id='execution'))
    problem=current['problems'][0]
    assert problem['problem_id']=='old-requirement' and problem['blocking_current']
    assert problem['feedback'][0]['source_review']=='review-v2'
    assert problem['requirement_state']['design_status']=='open'


def test_derived_partial_votes_reach_current_and_author_views_verbatim(monkeypatch):
    original=view(); plan=original['research']['artifacts'][0]
    criterion=plan['eligibility']['requirement_applicability'][0]['criterion']
    plan['eligibility'].update(qualification='ineligible',blocking_reasons=[criterion])
    plan['eligibility']['requirement_applicability'][0]['status']='open'
    votes=[{'reviewer_id':'independent-reviewer','verdict':'partial','reason':'The score target is not defined.',
            'required_changes':['Define the target and its formula together.'],'evidence_ids':[],
            'artifact_refs':['packet:/target/payload/analysis'], 'change_relation':'new_finding_on_unchanged_content'}]
    items={criterion:{'passed':False,'votes':deepcopy(votes)}}
    monkeypatch.setattr('edara.framework.policy.current_state.current_review_items',lambda conn,version:items)
    current=wire_view(enrich(None,original,execution_id='execution'))
    finding=current['current_task']['current_findings'][0]
    assert finding['blocking_current'] and finding['feedback'][0]['votes']==votes
    assert finding['feedback'][0]['source_review']=='review-v2'
    assert finding['feedback'][0]['source_version']=='plan-v2'
    assert finding['feedback'][0]['criterion']==criterion
    author=author_feedback(plan,original['problems'],review_items=items)
    assert author['problems'][0]['feedback']==finding['feedback']
    assert author['problems'][0]['requirement_state']['design_parts'][0]['votes']==votes
    assert problem_ids_for_criteria(current,[criterion],target_version='plan-v2')==['old-requirement']
    # The same pure mapping also accepts the actual derived criterion identity.
    child={**original['problems'][1],'problem_id':'part-problem','criterion':criterion}
    direct=author_feedback(plan,[child],review_items=items)
    assert direct['problems'][0]['feedback'][0]['votes']==votes
    assert original['problems'][1]['feedback'][0]['source_review']=='review-v1'
    passed=deepcopy(plan);passed['eligibility'].update(qualification='eligible',blocking_reasons=[])
    passed['eligibility']['requirement_applicability'][0]['status']='satisfied'
    quiet=author_feedback(passed,original['problems'],review_items={criterion:{'passed':True,'votes':[
        {'reviewer_id':'independent-reviewer','verdict':'pass','reason':'Already resolved long history '*100,'required_changes':[]}]}})
    assert 'Already resolved long history' not in canonical(quiet)
    assert quiet['requirement_states'][0]['design_parts'][0]['source_review']=='review-v2'


def test_old_policy_packets_replay_their_exact_prior_projection():
    original=view()
    for version in ['policy-selection-packet/v1','policy-selection-packet/v2','policy-selection-packet/v3']:
        packet=selection_packet([],original,version=version)
        saved={'user':json.dumps(packet,ensure_ascii=False)}
        before=canonical(packet)
        verify_saved_selection(saved,[],original)
        assert canonical(selection_packet([],original,version=version))==before
        assert packet['observation']['focus']['reason'].startswith('STALE FOCUS')
        assert 'current_task' not in packet['observation']


def test_focus_source_is_a_saved_command_and_target_not_the_new_head():
    with sqlite3.connect(':memory:') as conn:
        conn.row_factory=sqlite3.Row
        conn.execute('CREATE TABLE jobs(job_id TEXT PRIMARY KEY,payload TEXT)')
        conn.execute('CREATE TABLE policy_science_commands(idempotency_key TEXT PRIMARY KEY,result_json TEXT)')
        focus={'version_id':'plan-new','revision':4,'reason':'Original assignment against plan-old'}
        conn.execute('INSERT INTO jobs VALUES(?,?)',('author-job',json.dumps({'step_id':'author-step','decision':{'target_version':'plan-old'}})))
        conn.execute('INSERT INTO policy_science_commands VALUES(?,?)',('author-job:focus',json.dumps(focus)))
        before=conn.total_changes;conn.execute('PRAGMA query_only=ON')
        result=_focus_origin(conn,focus)
        assert result['source_status']=='verified_receipt'
        assert result['source_step_id']=='author-step' and result['source_target_version']=='plan-old'
        assert result['detail_ref']['target']=='author-job' and 'reason' not in result
        assert _focus_origin(conn,{**focus,'reason':'A guessed different reason'})['source_status']=='unknown'
        assert conn.total_changes==before


def test_current_review_carried_obligations_and_current_goal_wording_survive():
    original=view()
    original['research']['topic_contract']={'version_id':'new-contract','payload':{'questions':[{'rq_id':'rq-1','question':'Current authorized question.'}]}}
    original['research']['artifacts'][0]['eligibility']['carried_limits']=[{'requirement_id':'new-prep',
        'text':'Verify the declared fixture.', 'source_ref':'current-review','required_by':'plan_to_execution','verification_stage':'preparation'}]
    current=enrich(None,original,execution_id='execution')
    obligation=next(v for v in current['current_task']['requirements'] if v['original_requirement_id']=='new-prep')
    assert obligation['preparation_status']=='pending' and obligation['source_ref']=='current-review'
    assert current['current_task']['research_goals'][0]['question']=='Current authorized question.'
    assert current['current_task']['research_goals'][0]['source_contract_version']=='new-contract'


def test_v2_legacy_interpretation_text_is_history_not_a_current_model_obligation():
    current=enrich(None,view(),execution_id='execution')
    payload=current['research']['artifacts'][0]['payload']
    payload['design_contract']='plan-design/v2'
    payload['requirement_interpretations']=[{'legacy':'STALE STRENGTHENED OBLIGATION'}]
    result=wire_view(current)
    assert 'STALE STRENGTHENED' not in canonical(result)
    assert any(h['kind']=='legacy_requirement_interpretations' for h in result['historical_context'])
    assert current['research']['artifacts'][0]['payload']['requirement_interpretations'][0]['legacy']=='STALE STRENGTHENED OBLIGATION'
