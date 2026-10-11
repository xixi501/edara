"""Native run assembly. External providers are explicit, never legacy factories."""
from __future__ import annotations
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from .contracts import canonical_json_bytes
from .native_loop import NativeResearchLoop
from .research_work_policy import full_input
from .native_policy import NativePolicyModel, POLICY_PROMPT_BYTES
from .research_context import NativeResearchContext
from .research_workspace_v2 import ResearchWorkspaceV2
from .runtime_config import model_authorization, validate_config
from .runtime_registration import CODECS, VALIDATORS
from .store_v2 import AgentStateStoreV2, CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate, _checked_path
from .task_state import CAPSULE_SCHEMA, initialize_task, read_task_root


def now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')


def _topic_references(text, extra_urls=()):
    """Capture user-supplied links as auditable research leads, not evidence."""
    references = []
    seen = set()
    lines = list(text.splitlines())
    for line in lines + [str(url) for url in extra_urls]:
        for url in re.findall(r"https?://[^\s)>]+", line):
            url = url.rstrip(".,;:]")
            if url in seen:
                continue
            seen.add(url)
            lower = url.lower()
            kind = ("paper" if any(token in lower for token in ("arxiv.org", "doi.org", "nature.com", "openreview.net"))
                    else "project" if any(token in lower for token in ("github.com", "gitlab.com"))
                    else "dataset" if any(token in lower for token in ("huggingface.co", "kaggle.com", "zenodo.org"))
                    else "blog" if any(token in lower for token in ("medium.com", "mp.weixin.qq.com"))
                    else "other")
            references.append({"url": url, "kind": kind, "note": line.strip()[:2000]})
    return references


def package_sources():
    root = Path(__file__).resolve().parents[1]
    return {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*.py'))}


def local_directory(value, *, must_exist=True):
    if not isinstance(value,(str,Path)) or not Path(value).is_absolute():
        raise StateStoreError('Runtime resource and output locations must be explicit absolute paths.')
    path = _checked_path(Path(value))
    if sys.platform == 'win32' and path.drive.casefold() != 'd:':
        raise StateStoreError('Runtime resources and temporary files require the D drive.')
    if must_exist and not path.is_dir():
        raise StateStoreError('Configured local resources are unavailable.')
    return path


def create_context(config):
    memory = config['memory']
    if memory['mode'] == 'hybrid':
        from .local_embedding import LocalBGEEncoder
        def load_encoder():
            encoder = LocalBGEEncoder(local_directory(memory['model_root']))
            if encoder.identity['resource_manifest_sha256'] != memory['resource_manifest_sha256']:
                raise StateStoreError('Local embedding differs from the frozen runtime identity.')
            return encoder
        encoder = _DeferredResource(load_encoder)
        return NativeResearchContext(encoder=encoder, chunk_spans=lambda text: encoder.chunk_spans(text))
    # The lexical baseline is explicit and does not claim hybrid acceptance.
    return NativeResearchContext(encoder=None, chunk_spans=lambda text:[(0,len(text))], mode='lexical_baseline')


class _DeferredResource:
    """Open an optional local capability only when its consumer uses it."""
    def __init__(self, factory):
        self._factory, self._value = factory, None

    def __getattr__(self, name):
        if self._value is None:
            self._value = self._factory()
        return getattr(self._value, name)


def _skill_registry(workspace, config, *, proposer, reviewer, literature_provider,
                    acquisition, parser, models, selector, proposal_proposer,
                    proposal_reviewer, executor, analysis_root, preparation_acquirer=None, resource_fetch=None):
    """Assemble the same contracts for live ports and metadata-only preview."""
    from .native_proposal_state import NativeEvidenceBindSkill
    from .proposal_skills import ProposalDesignCapabilityPack
    from .research_evidence_skills import (LiteratureDiscoveryCapabilityPack,
        FullTextAtomizationCapabilityPack, EvidenceGraphCapabilityPack,
        PassageRankSkill, PASSAGE_RANK_CAPABILITY)
    from .skill import SkillRegistry
    packs = [LiteratureDiscoveryCapabilityPack(workspace,proposer,literature_provider,reviewer,reviewer.identity),
        FullTextAtomizationCapabilityPack(workspace,acquisition,proposer,reviewer,reviewer.identity,parser),
        EvidenceGraphCapabilityPack(workspace,proposer,reviewer,reviewer.identity,native_gaps=True)]
    skills = [skill for pack in packs for skill in pack.skills()]
    if selector is not None:
        skills = [PassageRankSkill(workspace, selector) if s.skill_spec['capability_id'] == PASSAGE_RANK_CAPABILITY else s for s in skills]
    target = config['control']['target']
    if target=='resource-preparation':skills=[]
    if config.get('resource_discovery'):
        from .resource_skills import ResourceSkill
        from .resource_discovery import CAPABILITIES as RESOURCE_CAPABILITIES
        skills.extend(ResourceSkill(workspace,cap,model=models['proposer'],identity=config['roles']['proposer']['identity'],
            fetch=resource_fetch,executor=executor,root=analysis_root.parent/'resource-discovery',
            model_version='v2' if config.get('prepared_subject_data') else 'v1') for cap in RESOURCE_CAPABILITIES)
    if target in {'proposal-prefix', 'exploratory-experiment'}:
        from .subject_api import subject_api_ports
        subject_setting = config.get('subject_api')
        subject_planning_catalog = tuple(
            {'port': name, 'identity': setting['identity'], 'limits': setting['limits']}
            for name, setting in subject_api_ports(subject_setting)
        ) if subject_setting is not None else ()
        skills.extend([NativeEvidenceBindSkill(workspace, rubrics=config.get('proposal_rubrics')),
            *ProposalDesignCapabilityPack(workspace, proposal_proposer, proposal_reviewer,
                subject_api_catalog=subject_planning_catalog, composite="v11" if config.get('proposal_rubrics') else "v10" if full_input(config.get("work_policy")) else "v8" if config.get("work_policy") else "v6").skills()])
    if target == 'exploratory-experiment':
        from .api_analysis_skills import APIAnalysisCapabilityPack
        from .paper_skills import PaperCapabilityPack, PaperModelPort
        skills.extend(APIAnalysisCapabilityPack(
            workspace, models['proposer'], models['scientific_reviewer'],
            config['roles']['proposer']['identity'], reviewer.identity,
            executor, analysis_root, development=bool(config.get('work_policy'))).skills())
        writer = PaperModelPort(models['proposer'], config['roles']['proposer']['identity'], role='proposer')
        paper_reviewer = PaperModelPort(models['scientific_reviewer'], reviewer.identity, role='scientific_reviewer')
        skills.extend(PaperCapabilityPack(workspace, writer.model, paper_reviewer.model,
            writer.identity, paper_reviewer.identity).skills())
    from .preparation_skills import PreparationSkill
    from .preparation_authority import CAPABILITIES
    for capability in CAPABILITIES:
        role='scientific_reviewer' if capability=='preparation.review' else 'proposer'
        skills.append(PreparationSkill(workspace,capability,model=models[role],identity=config['roles'][role]['identity'],
            executor=executor,root=analysis_root.parent/'preparation',acquirer=preparation_acquirer,
            version='v2' if config.get('preparation_workspace') else 'v1',
            environment_version='v3' if config.get('prepared_subject_data') else None))
    if target=='resource-preparation':return SkillRegistry(skills)
    if config.get('condition_aware_proposal'):
        # This explicit delivery ends at independent design Review. Execution
        # feasibility and its dialogue are not prerequisites for a research idea.
        return SkillRegistry(skills)
    from .scientific_skills import ScientificSkill
    from .scientific_authority import CAPABILITIES as SCIENCE_CAPABILITIES
    for cap in SCIENCE_CAPABILITIES:
        role='scientific_reviewer' if cap=='science.review' else 'proposer'
        skills.append(ScientificSkill(workspace,cap,model=models[role],identity=config['roles'][role]['identity'],
            rubrics=config.get('proposal_rubrics')))
    from .scientific_dialogue_skills import DialogueSkill
    from .scientific_dialogue import CAPABILITIES as DIALOGUE_CAPABILITIES
    for cap in DIALOGUE_CAPABILITIES:
        role="proposer" if cap=="science.respond" else "scientific_reviewer"
        skills.append(DialogueSkill(workspace,cap,model=models[role],identity=config["roles"][role]["identity"],
            rubrics=config.get('proposal_rubrics')))
    return SkillRegistry(skills)


def _with_subject_skill(registry, workspace, subject_port, config):
    if subject_port is not None:
        from .subject_api_skills import SubjectAPIBatchExperimentSkill
        return registry.extend((SubjectAPIBatchExperimentSkill(workspace, subject_port,
            require_structured_plan=config['schema_version'] != 'edara.api-research-config/v1'),))
    return registry


def skill_specs(config):
    """Return current native contracts without opening runtime resources or ports."""
    from types import SimpleNamespace
    config = validate_config(config)
    # Skill constructors bind these identities and inspect non-None model/selector
    # presence only. Assembly opens no provider, parser, execution or workspace resources.
    unused = object()
    proposer = SimpleNamespace(identity=config['roles']['proposer']['identity'], model=unused,
        rubrics=config.get('proposal_rubrics'),explicit_rubric_paths=bool(config.get('prepared_subject_data')),
        typed_method_parameters=bool(config.get('prepared_subject_data')),
        condition_aware_proposal=config.get('condition_aware_proposal'))
    reviewer = SimpleNamespace(identity=config['roles']['scientific_reviewer']['identity'], model=unused,
        rubrics=config.get('proposal_rubrics'), condition_aware_proposal=config.get('condition_aware_proposal'),
        review_version='v6' if config.get('proposal_rubrics') else 'v5' if full_input(config.get('work_policy')) else 'v4' if config.get('work_policy') else 'v3')
    registry = _skill_registry(unused, config, proposer=proposer, reviewer=reviewer,
        literature_provider=unused, acquisition=unused, parser=unused,
        models={'proposer': unused, 'scientific_reviewer': unused},
        selector=unused if config.get('decision_services') else None,
        proposal_proposer=proposer, proposal_reviewer=reviewer,
        executor=unused, analysis_root=Path('.'))
    registry = _with_subject_skill(registry, unused,
        unused if config.get('subject_api') is not None else None, config)
    return [skill.skill_spec for _, skill in sorted(registry._skills.items())]


def build_live_ports(store, workspace, config, context):
    from edara.llm.budget import LLMBudgetLedger
    from edara.llm.client import LLMClient
    from edara.network_policy import NetworkPolicy, load_network_policy
    from edara.network_cache import NetworkCache
    from edara.search.adapter import SearchAdapter
    from edara.search.literature_index import LiteratureIndex
    from .call_journal import ModelCallJournal
    from .model_transport import JournalModelTransport, NativeResearchJSONModel
    from .network_state import NetworkTransport
    from .native_proposal_state import proposal_review_history
    from .proposal_model_ports import ProposalModelProposer, ProposalModelReviewer
    from .research_evidence_skills import DoclingDocumentParser
    from .research_model_ports import DeepSeekEvidenceProposer, GLMEvidenceReviewer
    from .research_providers import LiveLiteratureProvider, LiveFullTextAcquisition
    from importlib.metadata import version, PackageNotFoundError
    if config.get('campaign') is None:
        raise StateStoreError(
            'Live research requires a frozen campaign binding with verified prices and remaining budget.'
        )
    def load_parser():
        resources = local_directory(config['parser']['artifacts_path'])
        from edara.stage1_docling import verify_parser_resources
        verify_parser_resources(resources, config['parser']['resource_manifest_sha256'])
        try:
            if version('docling') != config['parser']['version']:
                raise StateStoreError('Installed Docling differs from the frozen parser.')
        except PackageNotFoundError as error:
            raise StateStoreError('The optional local PDF parser is unavailable.') from error
        os.environ['EDARA_DOCLING_ARTIFACTS_PATH'] = str(resources)
        from .local_embedding import configure_process_storage
        configure_process_storage(store.run_dir / 'scratch')
        return DoclingDocumentParser(store.run_dir/'control'/'parser_processes')

    class RawResponsePolicy(NetworkPolicy):
        @property
        def cache_read(self):
            return False
        @property
        def cache_write(self):
            return False

    network = load_network_policy(config,config_dir=store.run_dir)
    network_cache = NetworkCache(network.cache_root,
                                 max_age_seconds=network.cache_max_age_seconds)
    literature_index = _DeferredResource(lambda: LiteratureIndex(network.cache_root / 'literature.sqlite3'))
    model_network = RawResponsePolicy(**network.__dict__)
    if config['campaign'] is None:
        from .stage_checkpoints import continuations
        if continuations(store.view()):
            raise StateStoreError('Live checkpoint continuations require the original shared campaign ledger.')
        ledger = LLMBudgetLedger(config['billing_policy'],store.run_dir/'model-budget.json')
    else:
        from .campaign_budget import CampaignLedger
        from .stage_checkpoints import execution_scope, ancestor_scopes
        ledger = CampaignLedger(config['campaign'],scope_id=execution_scope(store.view()),
            ancestor_scopes=ancestor_scopes(store.view()),
            response_model_exception=config.get('response_model_exception'))
        from .campaign_budget import policy_extends
        if not policy_extends(config['billing_policy'], ledger.receipt()['policy']):
            ledger.close()
            raise StateStoreError('Run billing policy differs from its frozen campaign.')
    LLMClient.configure_budget(ledger)
    from .account_queue import request_gate_for
    models,transports = {},{}
    from .model_capacity import effective_role_settings
    initial_view = store.view()
    # New-run assembly precedes the immutable task root; no calls can dispatch
    # until initialization commits. Existing runs always use saved authority.
    settings = (config['roles'] if initial_view.state_ref.sequence == 0
                and initial_view.get('task', 'root') is None
                else effective_role_settings(initial_view, config))
    for role, setting in settings.items():
        parameters = setting['parameters']
        # A larger authorized response also needs time to arrive. Keep the
        # existing 15-minute allowance for each 64K block of output capacity.
        response_timeout = 900 * max(1,(setting['limits']['request_output_token_bound']+65535)//65536)
        client = LLMClient(setting['base_url'],'',model=setting['identity']['model_id'],
            api_key_env=setting['api_key_env'],max_retries=0,timeout=response_timeout,
            network_policy=model_network,billing_mode='priced',
            request_options=parameters['request_options'], response_format_json=parameters['response_format_json'],
            billing_prompt_token_upper_bound=setting['limits']['request_input_token_bound'],
            billing_completion_token_upper_bound=parameters['max_tokens'])
        client.request_gate = request_gate_for(store.run_dir, setting)
        transport = JournalModelTransport(ModelCallJournal(store),client=client,identity=setting['identity'],ledger=ledger)
        transports[role] = transport
        if role != 'policy':
            models[role] = NativeResearchJSONModel(transport,role=role,context_factory=context,parameters=parameters)
    policy = NativePolicyModel(transports['policy'],context_factory=context,parameters=config['roles']['policy']['parameters'])
    network_transport = NetworkTransport(store)
    sources = config.get('literature_sources',['arxiv','openalex','crossref'])
    # Semantic Scholar grants one request per second cumulatively across all
    # endpoints. Keep a small margin below that ceiling for clock and network
    # jitter when the provider is enabled.
    search_rate_limit_delay = 1.1 if 'semantic_scholar' in sources else 1.0
    adapter = _DeferredResource(lambda: SearchAdapter(rate_limit_delay=search_rate_limit_delay,
        openalex_enabled='openalex' in sources,stage0_openalex_supplement='openalex' in sources,
        arxiv_pdf_max_bytes=config['network']['pdf_max_bytes'],network_policy=network,
        network_cache=network_cache, literature_index=literature_index,
        request_transport=network_transport,
        sources=tuple(sources)))
    if config.get('fixed_literature'):
        from .fixed_literature import FixedLiterature, FixedFullText
        literature_provider = FixedLiterature(config['fixed_literature'])
        acquisition = FixedFullText(config['fixed_literature'])
        sources = list(literature_provider.available_providers())
        provider_availability = literature_provider.available_providers
    else:
        literature_provider = LiveLiteratureProvider(adapter, providers=sources)
        acquisition = LiveFullTextAcquisition(adapter, store.run_dir)
        provider_availability = lambda: adapter.available_providers(sources, operation="search")
    proposer = DeepSeekEvidenceProposer(models['proposer'], providers=sources,
        provider_availability=provider_availability)
    reviewer = GLMEvidenceReviewer(models['scientific_reviewer'],
        identity=config['roles']['scientific_reviewer']['identity'])
    target = config['control']['target']
    parser = _DeferredResource(load_parser)
    selector = None
    if config.get('decision_services'):
        from .decisions import SERVICE
        from .decision_transport import NativeDecisionModel
        setting = config['decision_services'][SERVICE]
        client = LLMClient(setting['base_url'], '', model=setting['identity']['model_id'],
            api_key_env=setting['api_key_env'], max_retries=0, timeout=setting['timeout_seconds'],
            network_policy=model_network, billing_mode='priced')
        client.request_gate = request_gate_for(store.run_dir, setting)
        selector = NativeDecisionModel(ModelCallJournal(store), client=client, ledger=ledger, setting=setting)
        models[SERVICE] = selector
    proposal_proposer = proposal_reviewer = None
    if target in {'proposal-prefix', 'exploratory-experiment'}:
        resource_summary = None
        proposal_proposer = ProposalModelProposer(models['proposer'],config['roles']['proposer']['identity'],
            condition_aware_proposal=config.get('condition_aware_proposal'),
            rubrics=config.get('proposal_rubrics'),explicit_rubric_paths=bool(config.get('prepared_subject_data')),
            resource_summary=resource_summary, parts_version='v11' if config.get('proposal_rubrics') else 'v10' if full_input(config.get('work_policy')) else 'v8' if config.get('work_policy') else 'v6')
        proposal_reviewer = ProposalModelReviewer(models['scientific_reviewer'],reviewer.identity,
            condition_aware_proposal=config.get('condition_aware_proposal'),
            review_history=lambda:proposal_review_history(store.view(),models['scientific_reviewer']._operation_prefix),
            rubrics=config.get('proposal_rubrics'), resource_summary=resource_summary, review_version='v6' if config.get('proposal_rubrics') else 'v5' if full_input(config.get('work_policy')) else 'v4' if config.get('work_policy') else 'v3')
    executor = None
    if target in {'exploratory-experiment','resource-preparation'}:
        from .container_execution import DockerExperimentExecutor
        analysis = config['analysis']
        executor = DockerExperimentExecutor(**{
            **analysis['container'], 'executable': Path(analysis['container']['executable']),
            'timeout_seconds': analysis['timeout_seconds']})
    from .preparation_acquisition import PreparationAcquirer
    resource_fetch=None
    if config.get('resource_discovery'):
        from .resource_fetch import ResourceFetch
        resource_fetch=ResourceFetch(network_transport,store.run_dir/'resource-discovery'/'http',config['resource_discovery'])
    registry = _skill_registry(workspace, config, proposer=proposer, reviewer=reviewer,
        literature_provider=literature_provider, acquisition=acquisition, parser=parser,
        models=models, selector=selector, proposal_proposer=proposal_proposer,
        proposal_reviewer=proposal_reviewer, executor=executor, analysis_root=store.run_dir/'analysis',
        preparation_acquirer=PreparationAcquirer(network_transport),resource_fetch=resource_fetch)
    # The model-under-test is an explicit, independently budgeted Harness
    # port.  It is never inferred from the research roles and is only built
    # when the frozen run configuration contains a subject_api section.
    subject_port = None
    subject_setting = config.get('subject_api')
    if subject_setting is not None:
        from .subject_api import (LLMSubjectModelPort, SubjectModelCatalog,
                                  subject_api_ports)
        subject_ports = {}
        for name, setting in subject_api_ports(subject_setting):
            subject_ledger_path = Path(setting['ledger_path'])
            if config['schema_version'] == 'edara.api-research-config/v2' or config.get('prepared_subject_data'):
                if setting['billing_policy'] != config['billing_policy'] or subject_ledger_path != ledger.receipt_path:
                    raise StateStoreError('New Subject configuration requires the single frozen campaign ledger.')
                subject_ledger = ledger
            else:
                subject_ledger_path.parent.mkdir(parents=True, exist_ok=True)
                subject_ledger = LLMBudgetLedger(setting['billing_policy'], subject_ledger_path, allow_monotonic_extension=True)
            subject_parameters = setting['parameters']
            subject_timeout = 900 * max(
                1, (setting['limits']['request_output_token_bound'] + 65535) // 65536)
            subject_client = LLMClient(
                setting['base_url'], '', model=setting['identity']['model_id'],
                max_tokens=subject_parameters['max_tokens'],
                temperature=subject_parameters['temperature'],
                api_key_env=setting['api_key_env'], max_retries=0,
                timeout=subject_timeout, network_policy=model_network,
                billing_mode='priced',
                request_options=subject_parameters['request_options'],
                response_format_json=subject_parameters['response_format_json'],
                billing_prompt_token_upper_bound=setting['limits']['request_input_token_bound'],
                billing_completion_token_upper_bound=subject_parameters['max_tokens'])
            subject_client.request_gate = request_gate_for(store.run_dir, setting)
            subject_ports[name] = LLMSubjectModelPort(
                subject_client, identity=setting['identity'], ledger=subject_ledger)
        subject_port = SubjectModelCatalog(subject_ports)
    if subject_port is None:
        return registry,policy,tuple(models.values()),network_transport
    return registry,policy,tuple(models.values()),network_transport,subject_port


@dataclass
class Runtime:
    store: AgentStateStoreV2
    loop: NativeResearchLoop
    policy: NativePolicyModel
    context: NativeResearchContext
    subject_port: object | None = None

    def close(self):
        from edara.llm.client import LLMClient
        ledger = getattr(self.policy.transport,'ledger',None)
        if ledger is not None and LLMClient._budget_ledger is ledger:
            LLMClient.clear_budget()
        if ledger is not None and hasattr(ledger,'close'):
            ledger.close()
        close_subject = getattr(self.subject_port, 'close', None)
        if close_subject is not None:
            close_subject()
        subject_ledger = getattr(self.subject_port, 'ledger', None)
        if subject_ledger is not None and subject_ledger is not ledger and hasattr(subject_ledger, 'close'):
            subject_ledger.close()
        self.context.close()
        self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def stored_config(store):
    return validate_config(json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['config_capsule']))))


def open_store(
    path,
    *,
    writable=False,
    audit_on_open=True,
    incremental_audit=False,
    audit_cache_dir=None,
    audit_progress=None,
):
    if writable and (Path(path) / 'control' / 'checkpoint-building.json').exists():
        raise StateStoreError('Checkpoint restoration is incomplete; cannot resume it.')
    store = AgentStateStoreV2.open(local_directory(path),codecs=CODECS,validators=VALIDATORS,
        writable=writable,audit_on_open=audit_on_open,
        incremental_audit=incremental_audit, allow_codec_superset=True,
        audit_cache_dir=audit_cache_dir, audit_progress=audit_progress)
    # Source identity is provenance, not a global artifact compatibility gate.
    source_matches = store.view().source_manifest == {
        'runtime_schema':'edara.agent-runtime/v1', 'package_sources':package_sources()}
    store.source_manifest_matches = source_matches
    try:
        root = read_task_root(store.view())
        raw = _checked_path(store.run_dir/'inputs'/'topic.md').read_bytes()
        topic = store.read_object(ObjectRef.parse(root['initial_input_capsules'][0]))
        if hashlib.sha256(raw).hexdigest() != topic['source_sha256'] or raw.decode('utf-8-sig').strip() != topic['source_text']:
            raise StateStoreError('Captured original topic differs from its committed input.')
    except BaseException:
        store.close()
        raise
    return store


def _assemble(store, config, input_refs, context, ports_builder):
    from .research_work_policy import effective
    work_policy = effective(store.view())
    if work_policy is not None:
        config = dict(config, work_policy=work_policy)
    from edara.llm.client import LLMClient
    workspace = ResearchWorkspaceV2(store,input_refs=input_refs)
    previous = LLMClient._budget_ledger
    try:
        supplied = ports_builder(store,workspace,config,context)
        # Subject ports use the separately configured credentials and budget.
        if not isinstance(supplied, (tuple, list)) or len(supplied) not in {4, 5}:
            raise StateStoreError('Port builder must return (registry, policy, models, network[, subject_port]).')
        registry,policy,models,network = supplied[:4]
        subject_port = supplied[4] if len(supplied) == 5 else None
        registry = _with_subject_skill(registry, workspace, subject_port, config)
        if store.view().get('task', 'root') is None and not config.get('preparation_workspace'):
            from .skill import SkillRegistry
            from .preparation_authority import CAPABILITIES
            registry=SkillRegistry([s for key,s in registry._skills.items() if key not in CAPABILITIES])
        if store.view().get('task', 'root') is not None:
            from .resume_state import authorized_specs
            from .skill import SkillRegistry
            allowed = {s['capability_id'] for s in authorized_specs(store.view(),
                [s.skill_spec for s in registry._skills.values()])}
            registry = SkillRegistry([s for key, s in registry._skills.items() if key in allowed])
        loop = NativeResearchLoop(
            store,
            registry=registry,
            model_ports=models,
            network_transport=network,
            research_context=context,
        )
        return Runtime(store, loop, policy, context, subject_port)
    except BaseException:
        ledger = LLMClient._budget_ledger
        if ledger is not previous:
            LLMClient.clear_budget()
            if hasattr(ledger,'close'):
                ledger.close()
        raise


def create_run(path, *, topic_path, config, target,
               reference_urls=(), ports_builder=None, until=None, run_id=None):
    if until not in (None, 'design_ready'):
        raise StateStoreError('Unknown research stage boundary.')
    from .research_evidence_skills import build_research_topic_input
    config = validate_config(config,target=target)
    path = local_directory(path,must_exist=False)
    if ports_builder is None and target!='resource-preparation' and sys.platform == 'win32' and not str(path).isascii():
        raise StateStoreError('Windows run directory must be ASCII for isolated Docling parsing.')
    if path.exists() and any(path.iterdir()):
        raise StateStoreError('A new run requires an empty directory; use resume for existing work.')
    source = _checked_path(Path(topic_path))
    raw = source.read_bytes()
    text = raw.decode('utf-8-sig')
    if not text.strip():
        raise StateStoreError('The captured topic is empty.')
    topic = build_research_topic_input(topic=text.strip().splitlines()[0].lstrip('# ').strip(),
        intent=config['research']['intent'],source_id='captured-topic',
        source_sha256=hashlib.sha256(raw).hexdigest(),source_text=text.strip(),
        references=_topic_references(text.strip(), reference_urls))
    context = create_context(config)
    store = None
    runtime = None
    try:
        store = AgentStateStoreV2.create(path,codecs=CODECS,validators=VALIDATORS,run_id=run_id,
            source_manifest={'runtime_schema':'edara.agent-runtime/v1','package_sources':package_sources()})
        (path/'inputs').mkdir()
        with (path/'inputs'/'topic.md').open('xb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        input_ref = store.put_object('research_artifact',topic)
        runtime = _assemble(store, config, [input_ref], context,
                            ports_builder or build_live_ports)
        capsule = lambda content:store.put_blob('run_capsule',CAPSULE_SCHEMA,content).as_dict()
        registry = runtime.loop.registry
        root = dict(objective=topic['topic'],constraints=sorted(config['research']['constraints']),
            uncertainties=sorted(config['research']['uncertainties']),stop_conditions=['Deliver the independently checked target or an explicit pause.'],
            created_at=now(),initial_input_capsules=[input_ref.as_dict()],hard_budget=config['hard_budget'],
            permission_ceiling=dict(credential_access=True,external_execution=target in {'exploratory-experiment','resource-preparation'},filesystem_read=True,
                filesystem_write=True,model_calls=True,network=True,
                subject_api=target=='exploratory-experiment'),
            allowed_capabilities=sorted(['agent.plan.extend',*registry._skills]),
            policy_identity=config['roles']['policy']['identity'],
            reviewer_identity=dict(adapter_id='native-completion-v1',model_id='deterministic-native-completion',provider_endpoint_id='local-evaluator'),
            prompt_capsule=capsule(POLICY_PROMPT_BYTES),config_capsule=capsule(canonical_json_bytes(config)),
            budget_capsule=capsule(canonical_json_bytes(model_authorization(config))),
            kernel_capsule=capsule(canonical_json_bytes({'target':target,'sources':package_sources()})),
            skill_capsule=capsule(canonical_json_bytes([s.skill_spec for _,s in sorted(registry._skills.items())])),
            evaluator_capsule=capsule(b'native-fixed-view-completion/v1'))
        initialize_task(store,root)
        from .resume_state import ensure_implementation_binding
        ensure_implementation_binding(store, sources=package_sources(),
            skill_specs=[s.skill_spec for _, s in sorted(registry._skills.items())],
            created_at=now())
        runtime.loop.initialize_control(created_at=now())
        runtime.loop.initialize_plan(created_at=now())
        runtime.loop.initialize_direction(created_at=now())
        if until is not None:
            from .stage_boundary import arm
            arm(store, until=until, expected_state_ref=store.head(), created_at=now())
        return runtime
    except BaseException:
        if runtime is not None:
            runtime.close()
        else:
            context.close()
            if store is not None:
                store.close()
        raise


def resume_run(
    path,
    *,
    ports_builder=None,
    resource_resume=False,
    until=None,
    audit_cache_dir=None,
    audit_progress=None,
):
    store = open_store(
        path,
        writable=True,
        audit_on_open=False,
    )
    store.resume_diagnostics = {'audit': 'not_requested', 'audit_cache': 'unused' if audit_cache_dir is not None else 'not_requested'}
    context = None
    runtime = None
    try:
        if resource_resume:
            from .preparation_resources import reconcile, may_resume
            reconcile(store)
            if not may_resume(store.view()):
                raise StateStoreError('Resource reply does not authorize resuming this pause.')
        config = stored_config(store)
        context = create_context(config)
        root = read_task_root(store.view())
        runtime = _assemble(store, config,
                            [ObjectRef.parse(r) for r in root['initial_input_capsules']],
                            context, ports_builder or build_live_ports)
        from .resume_state import bind
        bind(store, sources=package_sources(),
             skill_specs=[s.skill_spec for _, s in sorted(runtime.loop.registry._skills.items())],
             created_at=now())
        if until is not None:
            if until != 'design_ready':
                raise StateStoreError('Unknown research stage boundary.')
            from .stage_boundary import arm
            arm(store, expected_state_ref=store.head(), created_at=now(),
                reason='Stop for design discussion before Subject collection.')
        runtime.loop.resume(created_at=now(), verify=False)
        return runtime
    except BaseException:
        if runtime is not None:
            runtime.close()
        else:
            if context is not None:
                context.close()
            store.close()
        raise
