"""Actual native Stage 0--3 with synthetic ports and journaled Proposal responses."""
import base64
import json
from unittest.mock import patch

import control_fixture as c
import proposal_fixture as p
from edara.agent.call_journal import ModelCallJournal
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_transport import NativeResearchJSONModel, DELIVERY_SCHEMA, read_provider_delivery, provider_response_content
from edara.agent.native_loop import NativeResearchLoop
from edara.agent.native_proposal_state import PROPOSAL_CODECS, NativeEvidenceBindSkill, validate_native_proposal_transition
from edara.agent.proposal_model_ports import ProposalModelProposer, ProposalModelReviewer
from edara.agent.proposal_skills import ProposalDesignCapabilityPack, PROPOSAL_CAPABILITIES, EVIDENCE_BIND_CAPABILITY
from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task, read_task_root
from edara.agent.research_memory import CAPSULE_V3_CODEC, context_query

NOW = c.NOW
from edara.agent.research_revision import CODECS as REVISION_CODECS, validate_transition as validate_revision
from edara.agent.api_analysis import CODECS as ANALYSIS_CODECS
CODECS = (*c.CODECS, *PROPOSAL_CODECS, CAPSULE_V3_CODEC, *REVISION_CODECS, *ANALYSIS_CODECS)
VALIDATORS = c.VALIDATORS | {'native_proposal':validate_native_proposal_transition, 'research_revision':validate_revision}


def context_factory(view, **kwargs):
    from edara.agent.model_budget_state import read_model_authorization
    limit = read_model_authorization(view)['roles'][kwargs['role']]['request_input_token_bound']
    return c.context_factory(view,**kwargs,request_token_limit=limit)


class ProposalTransport:
    def __init__(self, store, delegate):
        self.journal = ModelCallJournal(store)
        self.delegate, self.identity, self.ledger = delegate, delegate.identity, None
        self.sends, self.interrupt, self.content_suffix = 0, False, ""

    def response(self, prompt_text):
        prompt = json.loads(prompt_text.split('\n<output_correction>', 1)[0])
        if 'original_request' in prompt:
            prompt = prompt['original_request']['query']
            if isinstance(prompt, str):
                prompt = json.loads(prompt)
        operation = prompt['operation']
        value,_,_ = getattr(self.delegate, operation)(**prompt['inputs'])
        if operation in {'revise','review_design'}:
            value = {'operations' if operation == 'revise' else 'issues':value}
        if operation == 'review_design' and 'coverage_manifest' in prompt:
            value['coverage'] = dict(checked_ids=[item['item_id'] for item in prompt['coverage_manifest']],
                                     unresolved_ids=[])
        return value

    def obtain(self, call_id):
        if self.journal.record(call_id)['phase'] not in {'received','committed'}:
            request = self.journal.dispatch(call_id)
            prompt_text = context_query(request)
            value = self.response(prompt_text)
            raw = canonical_json_bytes({'model':self.identity['model_id'],
                'choices':[{'message':{'content':json.dumps(value) + self.content_suffix}}],
                'usage':{'prompt_tokens':5,'completion_tokens':2,'total_tokens':7}})
            self.journal.save_response(call_id,canonical_json_bytes({'schema_version':DELIVERY_SCHEMA,
                'provider_response_base64':base64.b64encode(raw).decode(),'budget_attempt':None}),
                usage={'input_tokens':5,'output_tokens':2,'total_tokens':7})
            self.sends += 1
            if self.interrupt:
                raise InterruptedError('Proposal response saved before scientific commit')
        raw,usage = self.journal.saved_response(call_id)
        response,_ = read_provider_delivery(raw,model_id=self.identity['model_id'],usage=usage)
        return provider_response_content(response),usage


def open_store(path, *, create=False):
    if create:
        return AgentStateStoreV2.create(path,codecs=CODECS,validators=VALIDATORS,
            source_manifest={'fixture':'native synthetic Stage 0--3; no live scientific acceptance'})
    return AgentStateStoreV2.open(path,codecs=CODECS,validators=VALIDATORS,writable=True)


def setup(store, *, initialize=False, joint_review=False):
    def initialize_proposal(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['control']['target'] = 'exploratory-experiment' if joint_review else 'proposal-prefix'
        if joint_review:
            config['schema_version'] = 'edara.api-research-config/v1'
        config['control']['limits'].update(max_steps=192,max_executor_calls=176)
        root['config_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        root['allowed_capabilities'] = sorted(set(root['allowed_capabilities']) | set(PROPOSAL_CAPABILITIES) | {EVIDENCE_BIND_CAPABILITY})
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['proposer'] = auth['roles']['policy'] | {'identity':p.PROPOSER_IDENTITY}
        # W11 and Proposal scientific reviews use one frozen independent identity.
        auth['roles']['scientific_reviewer'].update(max_calls=72,max_output_tokens=300000,request_output_token_bound=4096)
        root['budget_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(auth)).as_dict()
        # Keep the captured registry valid even in this compact offline fixture.
        from edara.agent.proposal_skills import MinimumExperimentDesignSkill
        specs = [MinimumExperimentDesignSkill(None, p.FakeProposer()).skill_spec]
        root['skill_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(specs)).as_dict()
        initialize_task(store,root)
    with patch.object(c,'initialize_task',initialize_proposal):
        loop,policy,policy_transport,reviewer,w11_transport = c.setup(store,initialize=initialize,steps=192)
    root = read_task_root(store.view())
    workspace = ResearchWorkspaceV2(store,input_refs=[ObjectRef.parse(r) for r in root['initial_input_capsules']])
    from edara.agent.research_evidence_skills import EVIDENCE_STATEMENT_CAPABILITY, EvidenceStatementExtractSkill
    from edara.agent.skill import SkillRegistry
    source_skill = loop.registry.resolve(EVIDENCE_STATEMENT_CAPABILITY)
    native_statements = EvidenceStatementExtractSkill(workspace,source_skill.proposer,native_gaps=True)
    loop.registry = SkillRegistry([native_statements if skill.skill_spec['capability_id']==EVIDENCE_STATEMENT_CAPABILITY
                                   else skill for skill in loop.registry._skills.values()])
    proposer_delegate, reviewer_delegate = p.FakeProposer(), p.FakeReviewer()
    reviewer_delegate.identity = c.f.IDENTITY
    transports = [ProposalTransport(store,delegate) for delegate in (proposer_delegate,reviewer_delegate)]
    models = [NativeResearchJSONModel(t,role=role,context_factory=context_factory,parameters={
        'max_tokens':4096,'temperature':0,'json_mode':True,'request_options':{},'response_format_json':True})
        for t,role in zip(transports,('proposer','scientific_reviewer'))]
    from edara.agent.native_proposal_state import proposal_review_history
    ports = ProposalModelProposer(models[0],transports[0].identity), ProposalModelReviewer(models[1],transports[1].identity,
        review_history=lambda:proposal_review_history(store.view(),models[1]._operation_prefix))
    registry = loop.registry.extend([NativeEvidenceBindSkill(workspace),
        *ProposalDesignCapabilityPack(workspace,*ports).skills()])
    loop = NativeResearchLoop(store,registry=registry,model_ports=[reviewer.model,*models])
    return loop,policy,transports
