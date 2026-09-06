"""Synthetic Policy output observations; no research sources or tool execution."""
from __future__ import annotations

import json
from edara.agent.contracts import canonical_json_bytes
from edara.agent.discovery_planning import selected_node
from edara.agent.policy import (_RESEARCH_POLICY_SYSTEM_PROMPT, _RESEARCH_POLICY_USER_TEMPLATE,
    validate_agent_policy_view_v3, validate_policy_decision_v2)
from edara.agent.research_autonomy import build_research_plan_intent
from edara.agent.research_context import request_token_upper_bound
from edara.agent.store_v2 import StateRef, StateStoreError
from .acceptance_probe import _probe

SCHEMA = 'edara.policy-output-probe/v1'


def cases():
    """Three fixed output shapes; these are not scientific decisions or real states."""
    intent=build_research_plan_intent(question='Which synthetic sensor notes need inspection?',
        evidence_goals=['Find synthetic calibration notes'],priorities=['Keep source identities'],
        strategy='breadth_first',uncertainties=['Synthetic source availability'])
    base=dict(schema_version='edara.agent-policy-view/v3',
        source_state_ref=StateRef('synthetic-policy-probe',4,'a'*64).as_dict(),
        objective='Inspect fictional sensor calibration notes for a format-only test.',
        constraints=['Use only the supplied synthetic actions.'],
        stop_conditions=['One valid decision captured.'],uncertainties=['No real research is performed.'],
        plan_node=dict(node_id='node-topic',capability_id='research.topic.frame',state='verified'),
        observations=[],prior_policy_failure=None,research_intent=intent,obligations=[],
        remaining_budget=dict(cost_microusd=100000,input_tokens=60000,output_tokens=32768,model_calls=10,steps=10))
    def action(key,kind,cap,node,description):
        return dict(action_id=key,action_type=kind,capability_id=cap,plan_node_id=node,description=description)
    def planning(key,cap,dependency):
        node=dict(node_id='node-'+key,capability_id=cap,dependencies=[dependency],state='pending')
        return action(key,'propose_plan_delta',cap,node['node_id'],
            'Choose this capability only if it addresses the information need.\n<node>\n'
            +canonical_json_bytes(node).decode().strip()+'\n</node>')
    pause=action('action-pause','pause','literature.search','node-topic','Pause if no useful action is available.')
    values={
        'execute':base|{'legal_actions':[action('action-inspect','execute_skill','research.topic.frame',
                                               'node-topic','Inspect the supplied synthetic topic.'),pause]},
        'plan':base|{'legal_actions':[planning('action-plan','literature.query.plan','node-topic'),pause]},
        'feedback':base|{'observations':[dict(observation_id='observation-empty',plan_node_id='node-search',
            status='failed',outcome='not_assessed',failure_class='resource_unavailable',
            reason_code='search_providers_unavailable',outputs={'candidate_count':0},evidence_status='not_assessed')],
            'legal_actions':[planning('action-replan','literature.query.plan','node-topic'),
                             planning('action-alternative','literature.search','node-backup-query'),pause]},
    }
    return {key:validate_agent_policy_view_v3(value) for key,value in values.items()}


def probe_policy(*, view, observation_id, directory, campaign, model, base_url, api_key_env,
                 parameters, input_bound=60000):
    view=validate_agent_policy_view_v3(view)
    if not observation_id or not parameters['json_mode'] or not parameters['response_format_json']:
        raise StateStoreError('Policy probe requires an explicit observation and JSON mode.')
    prompt=_RESEARCH_POLICY_USER_TEMPLATE.format(policy_view_json=canonical_json_bytes(view).decode())
    messages=[dict(role='system',content=_RESEARCH_POLICY_SYSTEM_PROMPT),
              dict(role='user',content=canonical_json_bytes({'query':prompt,'sources':[]}).decode())]
    if request_token_upper_bound(messages)>input_bound:
        raise StateStoreError('Synthetic Policy probe exceeds its reserved request bound.')
    def validate(content):
        decision=validate_policy_decision_v2(json.loads(content),view=view)
        if decision['decision_type']=='plan_delta':
            action=next(a for a in view['legal_actions'] if a['action_id']==decision['selected_action_id'])
            if decision['add_nodes']!=[selected_node(action)]:
                raise StateStoreError('Policy probe changed the selected input material binding.')
        return decision
    return _probe(directory=directory,campaign=campaign,model=model,base_url=base_url,
        api_key_env=api_key_env,parameters=parameters,messages=messages,schema=SCHEMA,
        validate_content=validate,observation_id=observation_id,input_bound=input_bound)
