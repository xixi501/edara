"""Explicit synthetic ports for CLI tests; never registered by the product CLI."""
from dataclasses import replace
import control_fixture as c
import evidence_fixture as e
import native_proposal_fixture as n
import proposal_fixture as p
import research_fixture as r
from edara.agent.model_transport import NativeResearchJSONModel
from edara.agent.native_policy import NativePolicyModel
from edara.agent.native_proposal_state import NativeEvidenceBindSkill, proposal_review_history
from edara.agent.proposal_model_ports import ProposalModelProposer, ProposalModelReviewer
from edara.agent.proposal_skills import ProposalDesignCapabilityPack
from edara.agent.research_evidence_skills import LiteratureDiscoveryCapabilityPack, FullTextAtomizationCapabilityPack, EvidenceGraphCapabilityPack
from edara.agent.runtime_config import template
from edara.agent.skill import SkillRegistry


class DeterministicPort:
    """A fixture has no model receipt for deterministic material generation."""
    def __init__(self, delegate):
        self.delegate = delegate
    def __getattr__(self,name):
        value = getattr(self.delegate,name)
        if not callable(value):
            return value
        def invoke(*args,**kwargs):
            if name in {'extract_atoms', 'review_atoms', 'extract_statements', 'review_relations'}:
                return [replace(batch, receipt=None) for batch in value(*args, **kwargs)]
            result,_,usage = value(*args,**kwargs)
            return result,None,usage
        return invoke


def configuration(target='proposal-prefix'):
    value = template(target)
    value['network']['mode'] = 'offline'
    value['memory']['mode'] = 'lexical_baseline'
    for role,identity in [('policy',c.POLICY_IDENTITY),('proposer',p.PROPOSER_IDENTITY),('scientific_reviewer',e.IDENTITY)]:
        value['roles'][role]['identity'] = dict(identity)
        value['roles'][role]['base_url'] = 'https://offline.invalid/v1'
    return value


def build_ports(store,workspace,config,context):
    reviewer_transport = e.OfflineTransport(store)
    model = NativeResearchJSONModel(reviewer_transport,role='scientific_reviewer',context_factory=context,
        parameters=config['roles']['scientific_reviewer']['parameters'])
    reviewer = e.Reviewer(model)
    reviewer.include_bounds = True
    policy_transport = c.PolicyTransport(store)
    policy = NativePolicyModel(policy_transport,context_factory=context,parameters=config['roles']['policy']['parameters'])
    proposal = config['control']['target']=='proposal-prefix'
    packs = [LiteratureDiscoveryCapabilityPack(workspace,DeterministicPort(r.FakeDiscoveryProposer()),r.FakeProviderSearch(),
                DeterministicPort(r.FakeDiscoveryReviewer()),e.IDENTITY),
        FullTextAtomizationCapabilityPack(workspace,r.FakeAcquisition(),DeterministicPort(r.FakeAtomProposer()),
                DeterministicPort(r.FakeAtomReviewer()),e.IDENTITY,e.Parser()),
        EvidenceGraphCapabilityPack(workspace,DeterministicPort(r.FakeEvidenceProposer()),reviewer,e.IDENTITY,native_gaps=True)]
    skills = [s for pack in packs for s in pack.skills()]
    models = [model]
    if proposal:
        delegates = p.FakeProposer(),p.FakeReviewer()
        delegates[1].identity = e.IDENTITY
        transports = [n.ProposalTransport(store,d) for d in delegates]
        native_models = [NativeResearchJSONModel(t,role=role,context_factory=context,parameters=config['roles'][role]['parameters'])
            for t,role in zip(transports,('proposer','scientific_reviewer'))]
        ports = ProposalModelProposer(native_models[0],p.PROPOSER_IDENTITY),ProposalModelReviewer(native_models[1],e.IDENTITY,
            review_history=lambda:proposal_review_history(store.view(),native_models[1]._operation_prefix))
        models.extend(native_models)
        skills.extend([NativeEvidenceBindSkill(workspace),*ProposalDesignCapabilityPack(workspace,*ports).skills()])
    return SkillRegistry(skills),policy,tuple(models),None
