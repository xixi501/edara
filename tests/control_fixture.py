"""Continuous native loop driven by explicit offline Policy and research ports."""
import base64
import json
from unittest.mock import patch

import evidence_fixture as f
from edara.agent.call_journal import ModelCallJournal
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_transport import DELIVERY_SCHEMA, read_provider_delivery, provider_response_content
from edara.agent.native_loop import NativeResearchLoop
from edara.agent.native_policy import NativePolicyModel, POLICY_PROMPT_BYTES
from edara.agent.network_state import NETWORK_CODEC, validate_network_transition
from edara.agent.run_control import CONTROL_CODECS, CONFIG_SCHEMA, validate_control_transition
from edara.agent.research_memory import ResearchMemoryIndex, MemoryQuery, build_context_capsule, CAPSULE_V2_CODEC, CAPSULE_V4_CODEC
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef
from edara.agent.task_state import initialize_task, CAPSULE_SCHEMA
from edara.agent.turn_state import TURN_CODECS, validate_turn_transition
from edara.agent.context_management import CODECS as CONTEXT_CODECS, validate_transition as validate_management

NOW = f.NOW
POLICY_IDENTITY = {'adapter_id':'offline-policy', 'model_id':'offline-policy', 'provider_endpoint_id':'offline'}
CODECS = (*f.CODECS, *TURN_CODECS, *CONTROL_CODECS, NETWORK_CODEC, CAPSULE_V2_CODEC, CAPSULE_V4_CODEC, *CONTEXT_CODECS)
VALIDATORS = f.VALIDATORS | {'turn':validate_turn_transition, 'control':validate_control_transition,
                           'network':validate_network_transition, 'context_management':validate_management}


def context_factory(view, *, role, system, prompt, identity, request_token_limit=None):
    # Match the runtime's separate request and retrieval budgets.
    if request_token_limit is None:
        from edara.agent.model_budget_state import read_model_authorization
        request_token_limit = read_model_authorization(view)['roles'][role]['request_input_token_bound']
    index = ResearchMemoryIndex(view, role=role, research_scope='fixture', encoder=None, mode='lexical_baseline')
    try:
        result = index.query(MemoryQuery(view.state_ref, role, 'fixture', prompt))
    finally:
        index.close()
    return build_context_capsule(result, instructions=system, model_identity=identity,
        count_tokens=lambda messages: sum((len(m['content'].encode())+3)//4 for m in messages),
        tokenizer_identity={'fixture':'utf8-four-byte-bound'},
        request_token_limit=request_token_limit,request_prompt=prompt if request_token_limit is not None else None)


class PolicyTransport:
    def __init__(self, store):
        self.journal = ModelCallJournal(store)
        self.identity = POLICY_IDENTITY
        self.sends = 0
        self.pause_next = False
        self.preferred_prefix = None
        self.choose_action = None
        self.intent_override = None
        self.decision_transform = None

    def obtain(self, call_id):
        if self.journal.record(call_id)['phase'] not in {'received','committed'}:
            request = self.journal.dispatch(call_id)
            from edara.agent.research_memory import context_query
            from edara.agent.policy_input_context import selection_view
            # The deterministic fixture planner inspects Kernel bindings;
            # production model requests expose only the selectable catalogue.
            view = selection_view(self.journal.store.view(), context_query(request))
            if 'materials' in view:
                from edara.agent.parameterized_planning import bind_selection
                expanded = []
                for action in view['legal_actions']:
                    if action['action_type'] != 'propose_plan_delta':
                        expanded.append(action)
                        continue
                    entries = [m for m in view['materials'] if m['capability_id'] == action['capability_id']]
                    groups = [[m] for m in entries]
                    if action['capability_id'] in {'literature.identity.merge','literature.fulltext.acquire'} and len(entries)>1:
                        groups.append(entries)
                    elif action['capability_id'] == 'literature.atom.focus':
                        by_review = {}
                        for entry in entries:
                            by_review.setdefault(tuple(entry['binding']['dependencies']), []).append(entry)
                        groups.extend(group for group in by_review.values() if len(group) > 1)
                    for group in groups:
                        ids = [m['material_id'] for m in group]
                        node, materials = bind_selection(view, action, ids)
                        expanded.append(action | {'plan_node_id':node['node_id'], '_material_ids':ids,
                            'description':' '.join(m['description'] for m in group) + '\n<node>\n' + json.dumps(node) + '\n</node>\n<materials>\n' + json.dumps(materials) + '\n</materials>'})
                view = view | {'legal_actions':expanded}
            actions = view['legal_actions']
            selected = next((a for a in actions if a['action_type'] == 'pause'), actions[0]) if self.pause_next else next(
                (a for a in actions if a['action_type'] != 'pause'), actions[0])
            planning = [a for a in actions if a['action_type'] == 'propose_plan_delta']
            if planning and not self.pause_next:
                # Explicit fake-provider policy; production never uses this order.
                from edara.agent.research_evidence_skills import (SHORTLIST_VERIFY_CAPABILITY, SCREEN_CAPABILITY,
                    IDENTITY_MERGE_CAPABILITY, SEARCH_CAPABILITY, QUERY_PLAN_CAPABILITY,
                    FULLTEXT_ACQUIRE_CAPABILITY, PASSAGE_RANK_CAPABILITY, ATOM_PLAN_CAPABILITY, ATOM_FOCUS_CAPABILITY,
                    PDF_PARSE_CAPABILITY, EVIDENCE_STATEMENT_CAPABILITY)
                priorities = [EVIDENCE_STATEMENT_CAPABILITY, ATOM_FOCUS_CAPABILITY, ATOM_PLAN_CAPABILITY, PASSAGE_RANK_CAPABILITY,
                              PDF_PARSE_CAPABILITY, FULLTEXT_ACQUIRE_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY, SCREEN_CAPABILITY, SEARCH_CAPABILITY,
                              IDENTITY_MERGE_CAPABILITY, QUERY_PLAN_CAPABILITY]
                direct_revisions = [a for a in planning if a['plan_node_id'].startswith('node-revision-')]
                if direct_revisions:
                    planning = direct_revisions
                from edara.agent.discovery_planning import selected_node
                from edara.agent.atomization_planning import selected_materials
                selected = min(planning, key=lambda a: ((priorities.index(a['capability_id'])
                    if a['capability_id'] in priorities else len(priorities)),
                    (len(selected_materials(a)) if a['capability_id'] == PASSAGE_RANK_CAPABILITY else -len(selected_materials(a)))
                    if a['plan_node_id'].startswith('node-atomization-') else -len(selected_node(a)['dependencies'])))
            if self.preferred_prefix:
                preferred = next((a for a in actions if a['plan_node_id'].startswith(self.preferred_prefix)), None)
                if preferred is not None:
                    selected = preferred
                    self.preferred_prefix = None
            if self.choose_action is not None:
                selected = self.choose_action(view, selected)
            from edara.agent.policy import _DECISION_ACTION_TYPE
            decision_type = next(k for k,v in _DECISION_ACTION_TYPE.items() if v == selected['action_type'])
            decision = dict(schema_version='edara.agent-policy-decision/v2', decision_type=decision_type,
                selected_action_id=selected['action_id'], reason_code='offline_legal_choice', add_nodes=[], research_intent=None)
            if decision_type == 'plan_delta':
                from edara.agent.discovery_planning import selected_node
                decision.update(add_nodes=[selected_node(selected)], research_intent=self.intent_override or view['research_intent'])
            if selected['action_id'] == 'agent.proposal.admit':
                decision['research_intent'] = self.intent_override or view['research_intent']
            if 'materials' in view:
                decision.pop('add_nodes')
                if decision['research_intent'] is not None:
                    decision['research_intent'] = {k:v for k,v in decision['research_intent'].items() if k not in {'schema_version','intent_id'}}
                decision.pop('decision_type')
                decision.pop('selected_action_id')
                decision.update(schema_version='edara.agent-skill-selection/v1', capability_id=selected['capability_id'], material_ids=selected.get('_material_ids', []))
            if self.decision_transform is not None:
                decision = self.decision_transform(view,selected,decision)
            raw = canonical_json_bytes({'model':self.identity['model_id'], 'choices':[{'message':{'content':json.dumps(decision)}}],
                                        'usage':{'prompt_tokens':5,'completion_tokens':2,'total_tokens':7}})
            self.journal.save_response(call_id, canonical_json_bytes({'schema_version':DELIVERY_SCHEMA,
                'provider_response_base64':base64.b64encode(raw).decode(),'budget_attempt':None}),
                usage={'input_tokens':5,'output_tokens':2,'total_tokens':7})
            self.sends += 1
        raw,usage = self.journal.saved_response(call_id)
        payload,_ = read_provider_delivery(raw, model_id=self.identity['model_id'], usage=usage)
        return provider_response_content(payload), usage


def open_store(path, *, create=False):
    if create:
        return AgentStateStoreV2.create(path, codecs=CODECS, validators=VALIDATORS,
            source_manifest={'fixture':'continuous offline W11, no real scientific acceptance'})
    return AgentStateStoreV2.open(path, codecs=CODECS, validators=VALIDATORS, writable=True)


def setup(store, *, initialize=False, steps=96, download_bytes=1024**3):
    def initialize_control_task(store, root):
        root['policy_identity'] = POLICY_IDENTITY
        root['prompt_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,POLICY_PROMPT_BYTES).as_dict()
        root['config_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes({'control':{
            'schema_version':CONFIG_SCHEMA,'target':'evidence-prefix','limits':{'max_steps':steps,'max_executor_calls':88,
            'max_network_requests':120,'max_download_bytes':download_bytes}}})).as_dict()
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['policy'] = auth['roles']['scientific_reviewer'] | {'identity':POLICY_IDENTITY,
            'max_calls':72,'max_input_tokens':900000,'max_output_tokens':300000,'request_input_token_bound':40000,
            'request_output_token_bound':4096}
        root['budget_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(auth)).as_dict()
        root['hard_budget'].update(max_model_calls=144,max_input_tokens=1800000,max_output_tokens=600000,max_plan_deltas=192)
        initialize_task(store,root)
        # Plan initialization below is the actual native minimum plan.
        from edara.agent.run_control import control_batch
        store.commit(store.head(),control_batch(store,status='running',reason_code='initialized',created_at=NOW))
    with patch.object(f,'initialize_task',initialize_control_task):
        registry,reviewer,review_transport = f.setup(store,initialize=initialize)
    reviewer.include_bounds = True
    loop = NativeResearchLoop(store,registry=registry,model_ports=(reviewer.model,))
    policy_transport = PolicyTransport(store)
    policy = NativePolicyModel(policy_transport,context_factory=context_factory,parameters={
        'max_tokens':128,'temperature':0,'json_mode':True,'request_options':{},'response_format_json':True})
    return loop,policy,policy_transport,reviewer,review_transport
