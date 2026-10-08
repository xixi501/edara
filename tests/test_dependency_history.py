from types import SimpleNamespace
from edara.agent import proposal_dependency_history as history


def test_revision_continuation_preserves_original_dependency_objection(monkeypatch):
    from edara.agent import execution_state, plan_state, proposal_dependency_views
    from edara.agent.proposal_capability_routing import REVISION_CONTINUATION_PREFIX
    from edara.agent.store_v2 import ObjectRef
    def ref(key, schema='fixture'):
        return ObjectRef('fixture', 'research_artifact', schema, key * 64, 1)
    attempt, execution, prepared, composition, draft = [ref(k) for k in 'abcde']
    continuation = REVISION_CONTINUATION_PREFIX + attempt.sha256
    binding = dict(source_id='s36', scope='step', step_ids=['record'], requires=['s28','s29'])
    old = dict(binding, requires=['s32','s33'])
    original = dict(source_id='s36', path=['procedure',0], value={'operation':'record'}, value_sha256='f'*64)
    records = {
        attempt:dict(source_execution=execution.as_dict()),
        execution:dict(prepared_ref=prepared.as_dict()),
        prepared:dict(invocation=dict(plan_node_id='revision')),
        composition:dict(attempts=[dict(call_id='coverage')]),
        draft:dict(call_id='coverage', purpose='dependency_coverage', ordinal=1,
            source_state_ref=dict(sequence=2), receipt_ref={'sha256':'9'*64},
            authority_inputs=dict(original_inputs={}, dependencies={},
                candidate_declaration=dict(bindings=[binding]),
                dependency_recheck=dict(declaration=dict(bindings=[old]))),
            candidate=dict(issues=[dict(source_id='s36', reason='Check historical dependencies')]))}
    composition = SimpleNamespace(object_schema='edara.proposal-composition/v6', key=composition)
    view = SimpleNamespace(references=lambda collection:[('x',attempt)] if collection=='action_attempts' else [('y',draft)],
        reference=lambda *_:composition,
        read_object=lambda r:records[getattr(r,'key',r)])
    nodes = [('review',[continuation]),(continuation,['anchor']),('anchor',[]),('revision',['design']),('design',[])]
    monkeypatch.setattr(plan_state,'read_plan',lambda _:dict(nodes=[dict(node_id=k,dependencies=v) for k,v in nodes]))
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda _:[dict(
        skill_invocation=dict(plan_node_id='design',capability_id='proposal.experiment.design'),
        skill_result=dict(output_artifact_sha256=['x']))])
    monkeypatch.setattr(proposal_dependency_views,'inventory',lambda *_:dict(inventory_sha256='8'*64,sources=[original]))
    result = history.history(view,dict(plan_node_id='review'))
    assert len(result)==1
    assert result[0]['original_source']==original
    assert result[0]['binding_difference']['requires']==dict(previous=['s32','s33'],current=['s28','s29'])
    assert result[0]['reviewer_receipt_ref']=={'sha256':'9'*64}
    assert result[0]['latest_declared_binding']==binding
