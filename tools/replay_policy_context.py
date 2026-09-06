"""Capture a frozen run read-only; rebuild only its decision representation offline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def capture(run, diagnosis):
    # Execute this command with the run's original installed package.
    from edara.agent import runtime
    from edara.agent.store_v2 import StateRef
    from edara.agent.plan_state import read_plan
    from edara.agent.task_state import read_task_root
    from edara.agent.research_kernel import native_kernel
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.run_control import remaining_budget
    from edara.agent.discovery_planning import current_intent
    from edara.agent.policy import validate_agent_policy_view_v3
    from edara.agent.research_context import context_sources
    from edara.agent.research_memory import _source_text
    with runtime.open_store(run) as store:
        view = store.view(StateRef.parse(diagnosis['state_ref']))
        root, plan = read_task_root(view), read_plan(view)
        kernel = native_kernel(view)
        prepared = kernel.prepare_turn(plan=plan)
        executions = read_skill_executions(view)
        fields = ('observation_id','plan_node_id','status','outcome','failure_class','reason_code','outputs','evidence_status')
        budget = remaining_budget(view)
        policy = validate_agent_policy_view_v3(dict(schema_version='edara.agent-policy-view/v3',
            source_state_ref=view.state_ref.as_dict(),
            **{k:root[k] for k in ('objective','constraints','stop_conditions','uncertainties')},
            plan_node={k:prepared.plan_node[k] for k in ('node_id','capability_id','state')},
            observations=[{k:e['observation'][k] for k in fields} for e in executions[-8:]],
            legal_actions=list(prepared.legal_actions),
            remaining_budget={k:budget[k] for k in ('steps','model_calls','input_tokens','output_tokens','cost_microusd')},
            prior_policy_failure=None,research_intent=current_intent(view),obligations=kernel.policy_obligations(prepared)))
        _, required = context_sources(view, role='policy')
        hits = []
        for key, ref in view.references('memories'):
            item = view.read_object(ref)
            if item['status'] == 'active' and 'policy' in item['roles'] and item['source_ref']['sha256'] in required:
                hits.append(dict(memory_id=key,memory_ref=ref.as_dict(),source_ref=item['source_ref'],
                    text=_source_text(view,item),start=item['start'],end=item['end'],status=item['status'],
                    score=1.0,required=True,text_field=item['text_field']))
        return dict(state_ref=view.state_ref.as_dict(),plan=plan,task_root=root,policy_view=policy,
            outputs={e['skill_invocation']['plan_node_id']:e['skill_result']['outputs'] for e in executions},
            artifacts={ref.sha256:view.read_object(ref) for collection in ('inputs','research_artifacts') for _,ref in view.references(collection)},
            required_hits=hits,old_diagnosis=diagnosis,source_manifest=store._metadata['source_manifest'])


def replay(snapshot):
    from edara.agent.discovery_planning import choices
    from edara.agent.parameterized_planning import catalogue
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel
    from edara.agent.policy import validate_agent_policy_view_v3, policy_messages
    from edara.agent.research_memory import MemoryHit, MemoryQuery, MemoryResult, build_context_capsule
    from edara.agent.research_context import request_token_upper_bound
    from edara.agent.store_v2 import StateRef, ObjectRef, digest
    from edara.agent.contracts import canonical_json_bytes
    context = SimpleNamespace(plan=snapshot['plan'],task_root=snapshot['task_root'],store=None,
                              workspace=SimpleNamespace(read_json=lambda sha:snapshot['artifacts'][sha]))
    # The captured execution outputs are immutable input to pure choice derivation.
    with patch('edara.agent.research_capability_routing.outputs_by_node',return_value=snapshot['outputs']):
        actions, materials = catalogue(choices(context))
    actions = [{**a,'action_id':a['capability_id']} for a in actions]
    actions.extend({**a,'action_id':a['capability_id']} for a in snapshot['policy_view']['legal_actions'] if a['action_type']=='pause')
    view = validate_agent_policy_view_v3(snapshot['policy_view'] | dict(schema_version='edara.agent-policy-view/v4',
        legal_actions=actions,materials=list(materials)))
    system,prompt = policy_messages(view)
    hits = tuple(MemoryHit(**(h | dict(memory_ref=ObjectRef.parse(h['memory_ref']),source_ref=ObjectRef.parse(h['source_ref'])))) for h in snapshot['required_hits'])
    query = MemoryQuery(StateRef.parse(snapshot['state_ref']),'policy',snapshot['task_root']['task_id'],
                        view['objective'],tuple(h.memory_id for h in hits),limit=80)
    result = MemoryResult(query,digest(snapshot['required_hits']),hits,'lexical_baseline')
    capsule = build_context_capsule(result,instructions=system,model_identity=snapshot['task_root']['policy_identity'],
        count_tokens=request_token_upper_bound,tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
        request_token_limit=snapshot['old_diagnosis']['request_limit'],request_prompt=prompt)
    return dict(schema_version='edara.parameterized-context-replay/v1',verdict='passed',state_ref=snapshot['state_ref'],
        model_calls=0,old_run_mutations=0,old_required_request_bound=snapshot['old_diagnosis']['required_request_byte_bound'],
        new_required_request_bound=capsule['token_count'],request_limit=capsule['token_limit'],
        required_memory_bound=capsule['retrieval_token_count'],required_memory_count=len(hits),
        field_bytes={k:len(canonical_json_bytes(v)) for k,v in view.items()},policy_view=view,capsule=capsule,
        interpretation='Pure representation replay with the same required source fragments; no new hybrid retrieval or scientific acceptance claim.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('capture','replay'))
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--run',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    data = json.loads(raw)
    result = capture(args.run,data) if args.mode=='capture' else replay(data)
    result['input_sha256']=hashlib.sha256(raw).hexdigest()
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k in {'verdict','new_required_request_bound','old_required_request_bound','required_memory_count'}},ensure_ascii=True))


if __name__ == '__main__':
    main()
