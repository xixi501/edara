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
from .native_policy import NativePolicyModel, POLICY_PROMPT_BYTES
from .projection_store import (ProjectionCoordinator, create_projection_stores,
                               open_projection_stores)
from .research_context import NativeResearchContext
from .research_workspace_v2 import ResearchWorkspaceV2
from .runtime_config import (CODING_SCHEMAS, JOINT_SCHEMAS, SEPARATED_SCHEMA,
                             model_authorization, validate_config)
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


def _requeue_source_update_failure(store, *, source_update_ref):
    """Re-open one invalid model-output node after an explicit source update."""
    from .plan_state import prepare_plan_updates, read_plan
    from .research_capability_routing import research_node
    from .run_control import control_batch, run_status

    status = run_status(store.view(), fast=True)
    if (
        status["status"] != "paused"
        or status["reason_code"]
        not in {"no_legal_action", "model_output_stagnation"}
    ):
        return None
    plan = read_plan(store.view())
    if plan is None or any(
        node["state"] in {"ready", "pending", "running"}
        for node in plan["nodes"]
    ):
        return None
    nodes = {node["node_id"]: node for node in plan["nodes"]}
    failed = None
    for _, reference in store.view().references("action_attempts"):
        attempt = store.read_object(reference)
        failed_node = nodes.get(str(attempt["plan_node_id"]))
        if (
            attempt["result"]["state"] == "rejected"
            and attempt["result"]["reason_code"] == "model_output_invalid"
            and failed_node is not None
            and failed_node["state"] == "failed"
        ):
            failed = attempt
    if failed is None:
        return None
    failed_node = nodes.get(str(failed["plan_node_id"]))
    if failed_node is None or failed_node["state"] != "failed":
        return None
    retry = research_node(
        str(failed_node["capability_id"]),
        list(failed_node["dependencies"]),
        {
            "source_update_retry_from": failed_node["node_id"],
            "source_update_ref": source_update_ref.sha256,
        },
        state="ready",
    )
    if retry["node_id"] in nodes:
        return retry["node_id"]
    updates = prepare_plan_updates(
        store,
        expected_head=store.head(),
        plan_id=plan["plan_id"],
        nodes=[*plan["nodes"], retry],
        created_at=now(),
    )
    control = control_batch(
        store,
        status="running",
        reason_code="resumed",
        created_at=now(),
    )
    store.commit(
        store.head(),
        CommitBatch(
            (*control.updates, *updates),
            reason="source_update_retry_queued",
        ),
    )
    return retry["node_id"]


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
        encoder = LocalBGEEncoder(local_directory(memory['model_root']))
        if encoder.identity['resource_manifest_sha256'] != memory['resource_manifest_sha256']:
            raise StateStoreError('Local embedding differs from the frozen runtime identity.')
        return NativeResearchContext(encoder=encoder, chunk_spans=encoder.chunk_spans)
    # The lexical baseline is explicit and does not claim hybrid acceptance.
    return NativeResearchContext(encoder=None, chunk_spans=lambda text:[(0,len(text))], mode='lexical_baseline')


def build_live_ports(store, workspace, config, context):
    from edara.llm.budget import LLMBudgetLedger
    from edara.llm.client import LLMClient
    from edara.network_policy import NetworkPolicy, load_network_policy
    from edara.search.adapter import SearchAdapter
    from .call_journal import ModelCallJournal
    from .model_transport import JournalModelTransport, NativeResearchJSONModel
    from .network_state import NetworkTransport
    from .native_proposal_state import NativeEvidenceBindSkill, proposal_review_history
    from .proposal_model_ports import ProposalModelProposer, ProposalModelReviewer, ExperimentModelReviewer
    from .proposal_skills import ProposalDesignCapabilityPack, ExperimentResourceCapabilityPack
    from .experiment_resources import HTTPSResourceFetcher
    from .experiment_cycle import CodexCLIAdapter, LocalExperimentRunner
    from .experiment_skills import ExperimentCapabilityPack
    from .exploration_basis import NativeExplorationBindSkill, NativeResearchMaterialsBindSkill
    from .research_evidence_skills import (LiteratureDiscoveryCapabilityPack, FullTextAtomizationCapabilityPack,
        EvidenceGraphCapabilityPack, DoclingDocumentParser)
    from .research_model_ports import DeepSeekEvidenceProposer, GLMEvidenceReviewer
    from .research_providers import LiveLiteratureProvider, LiveFullTextAcquisition
    from .skill import SkillRegistry
    from importlib.metadata import version, PackageNotFoundError
    if config['network']['mode'] == 'offline':
        raise StateStoreError('Offline CLI cannot dispatch live providers; synthetic ports belong to the test harness.')
    if config.get('campaign') is None:
        raise StateStoreError(
            'Live research requires a frozen campaign binding with verified prices and remaining budget.'
        )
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

    class RawResponsePolicy(NetworkPolicy):
        @property
        def cache_read(self):
            return False
        @property
        def cache_write(self):
            return False

    network = load_network_policy(config,config_dir=store.run_dir)
    model_network = RawResponsePolicy(**network.__dict__)
    if config['campaign'] is None:
        ledger = LLMBudgetLedger(config['billing_policy'],store.run_dir/'model-budget.json')
    else:
        from .campaign_budget import CampaignLedger
        ledger = CampaignLedger(config['campaign'],scope_id=store.head().run_id,
            response_model_exception=config.get('response_model_exception'))
        from .campaign_budget import policy_extends

        if not policy_extends(config['billing_policy'], ledger.receipt()['policy']):
            ledger.close()
            raise StateStoreError('Run billing policy differs from its frozen campaign.')
    LLMClient.configure_budget(ledger)
    models,transports = {},{}
    for role, setting in config['roles'].items():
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
        transport = JournalModelTransport(ModelCallJournal(store),client=client,identity=setting['identity'],ledger=ledger)
        transports[role] = transport
        if role != 'policy':
            models[role] = NativeResearchJSONModel(transport,role=role,context_factory=context,parameters=parameters)
    policy = NativePolicyModel(transports['policy'],context_factory=context,parameters=config['roles']['policy']['parameters'])
    network_transport = NetworkTransport(store)
    sources = config.get('literature_sources',['arxiv','openalex'])
    adapter = SearchAdapter(openalex_enabled='openalex' in sources,stage0_openalex_supplement='openalex' in sources,
        arxiv_pdf_max_bytes=config['network']['pdf_max_bytes'],network_policy=network,request_transport=network_transport)
    proposer,reviewer = DeepSeekEvidenceProposer(models['proposer'],providers=sources),GLMEvidenceReviewer(models['scientific_reviewer'])
    if reviewer.identity != config['roles']['scientific_reviewer']['identity']:
        raise StateStoreError('Scientific reviewer differs from the configured native role.')
    target = config['control']['target']
    proposal = target in {'proposal-prefix', 'exploratory-experiment'}
    packs = [LiteratureDiscoveryCapabilityPack(workspace,proposer,LiveLiteratureProvider(adapter,providers=sources),reviewer,reviewer.identity),
        FullTextAtomizationCapabilityPack(workspace,LiveFullTextAcquisition(adapter,store.run_dir),proposer,reviewer,reviewer.identity,DoclingDocumentParser(store.run_dir/'control'/'parser_processes')),
        EvidenceGraphCapabilityPack(workspace,proposer,reviewer,reviewer.identity,native_gaps=True)]
    skills = [skill for pack in packs for skill in pack.skills()]
    if proposal:
        resource_summary = config.get('exploration', {}).get('resource_summary')
        from .subject_api import subject_api_ports
        subject_setting = config.get('subject_api')
        subject_planning_catalog = tuple(
            {
                'port': name,
                'identity': setting['identity'],
                'limits': setting['limits'],
            }
            for name, setting in subject_api_ports(subject_setting)
        ) if subject_setting is not None else ()
        proposal_proposer = ProposalModelProposer(models['proposer'],config['roles']['proposer']['identity'],
            resource_summary=resource_summary)
        proposal_reviewer = ProposalModelReviewer(models['scientific_reviewer'],reviewer.identity,
            review_history=lambda:proposal_review_history(store.view(),models['scientific_reviewer']._operation_prefix),
            resource_summary=resource_summary)
        if target == 'exploratory-experiment':
            legacy_materials = (
                store.view().reference('exploration_basis', 'current') is not None
                or store.view().reference('experiment_inputs', 'current') is not None
            )
            binding = (
                NativeExplorationBindSkill(workspace)
                if legacy_materials
                else NativeEvidenceBindSkill(workspace)
            )
            if legacy_materials:
                skills.append(NativeResearchMaterialsBindSkill(workspace))
        else:
            binding = NativeEvidenceBindSkill(workspace)
        skills.extend([binding,*ProposalDesignCapabilityPack(workspace,proposal_proposer,proposal_reviewer,
            joint_review=config['schema_version'] in JOINT_SCHEMAS,
            grouped=config['schema_version'] in {'edara.agent-runtime-config/v8','edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'},
            separated=config['schema_version'] in {SEPARATED_SCHEMA,'edara.agent-runtime-config/v11'},
            subject_api_catalog=subject_planning_catalog).skills()])
        if config['schema_version']=='edara.agent-runtime-config/v11':
            from .paper_skills import PaperCapabilityPack, PaperModelPort
            writer = PaperModelPort(models['proposer'],config['roles']['proposer']['identity'],role='proposer')
            paper_reviewer = PaperModelPort(models['scientific_reviewer'],reviewer.identity,role='scientific_reviewer')
            skills.extend(PaperCapabilityPack(workspace,writer.model,paper_reviewer.model,
                writer.identity,paper_reviewer.identity).skills())
    if target == 'exploratory-experiment':
        experiment = config['experiment']
        resource_root = local_directory(experiment['resource_root'], must_exist=False)
        joint = config['schema_version'] in JOINT_SCHEMAS
        python_executable = _checked_path(Path(experiment['python_executable'] or sys.executable))
        if not joint and (not python_executable.is_file() or (sys.platform == 'win32' and python_executable.drive.casefold() != 'd:')):
            raise StateStoreError('Experiment Python requires an existing D-drive executable.')
        catalog = {key:_checked_path(Path(value)) for key,value in experiment['local_catalog'].items()}
        from .experiment_resources import environment_binding
        from .resource_supply import resource_supply_catalog
        resources = config.get('exploration', {})
        environment = environment_binding(resources.get('resource_summary'), (resources.get('container') or {}).get('image'))

        def supplied_resources(card_sha256, source_state_ref):
            fixed = store.view(StateRef.parse(source_state_ref))
            return resource_supply_catalog(fixed, card_sha256)

        skills.extend(ExperimentResourceCapabilityPack(workspace,resource_root,
            catalog,HTTPSResourceFetcher(network_transport),experiment['max_asset_bytes'], environment,
            supplied_resources).skills())
        experiment_reviewer = ExperimentModelReviewer(models['scientific_reviewer'], reviewer.identity)
        if joint:
            from .codex_coding import CodeOnlyCodex
            from .container_execution import DockerExperimentExecutor
            from .isolated_experiment import IsolatedCodingAdapter, IsolatedExperimentRunner
            isolation = config['exploration']
            frozen_container,coding = isolation['container'],isolation['coding']
            if frozen_container is None or coding is None:
                raise StateStoreError('Joint exploration cannot fall back to host coding or execution.')
            executor = DockerExperimentExecutor(**{**frozen_container,'executable':Path(frozen_container['executable']),
                                                   'timeout_seconds':experiment['run_timeout_seconds']})
            if config['schema_version'] in {'edara.agent-runtime-config/v7','edara.agent-runtime-config/v8','edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'}:
                from .codex_container import ContainerCodex, DockerCodingExecutor
                coder = ContainerCodex(DockerCodingExecutor(**{**frozen_container,
                    'executable':Path(frozen_container['executable']), 'image':coding['image'],
                    'subscription_directory':Path(coding['subscription_directory']),
                    'https_proxy':coding.get('https_proxy'),
                    'timeout_seconds':experiment['coding_timeout_seconds']}))
            else:
                attestation = json.loads(_checked_path(Path(coding['tool_attestation'])).read_bytes())
                coder = CodeOnlyCodex(executable=Path(experiment['codex_executable']),home=Path(coding['home']),
                    tool_attestation=attestation,timeout_seconds=experiment['coding_timeout_seconds'])
            coding_adapter = IsolatedCodingAdapter(coder=coder,executor=executor,
                environment=isolation['resource_summary'],max_rounds=coding['max_rounds'],workspace=workspace)
            runner = IsolatedExperimentRunner(executor)
        else:
            coding_adapter = CodexCLIAdapter(Path(experiment['codex_executable']),timeout_seconds=experiment['coding_timeout_seconds'])
            runner = LocalExperimentRunner(python_executable=python_executable,timeout_seconds=experiment['run_timeout_seconds'])
        skills.extend(ExperimentCapabilityPack(workspace,
            codex_adapter=coding_adapter,
            work_root=store.run_dir/'experiments', python_executable=python_executable,
            runner=runner,reviewer=experiment_reviewer,isolated=joint,
            grouped=config['schema_version'] in {'edara.agent-runtime-config/v8','edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'},
            repairable=config['schema_version'] in {'edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'}, separated=config['schema_version'] in {SEPARATED_SCHEMA,'edara.agent-runtime-config/v11'}).skills())
        if config['schema_version'] in {'edara.agent-runtime-config/v8','edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'}:
            from .measurement_skills import (MeasurementModelPort, MeasurementModelSkill, ExperimentVerifySkill,
                PLAN_CAPABILITY, REVIEW_CAPABILITY, CHECKER_CAPABILITY)
            from .experiment_input import AdoptExperimentDesignSkill
            measuring_proposer = MeasurementModelPort(models['proposer'],config['roles']['proposer']['identity'])
            measuring_reviewer = MeasurementModelPort(models['scientific_reviewer'],reviewer.identity)
            skills.extend([AdoptExperimentDesignSkill(workspace),
                MeasurementModelSkill(workspace,measuring_proposer,PLAN_CAPABILITY,repairable=config['schema_version'] in {'edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'}, separated=config['schema_version'] in {SEPARATED_SCHEMA,'edara.agent-runtime-config/v11'}),
                MeasurementModelSkill(workspace,measuring_reviewer,REVIEW_CAPABILITY,repairable=config['schema_version'] in {'edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'}, separated=config['schema_version'] in {SEPARATED_SCHEMA,'edara.agent-runtime-config/v11'}),
                MeasurementModelSkill(workspace,measuring_proposer,CHECKER_CAPABILITY,executor=executor,work_root=store.run_dir/'experiments',repairable=config['schema_version'] in {'edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'}, separated=config['schema_version'] in {SEPARATED_SCHEMA,'edara.agent-runtime-config/v11'}),
                ExperimentVerifySkill(workspace,executor,store.run_dir/'experiments',separated=config['schema_version'] in {SEPARATED_SCHEMA,'edara.agent-runtime-config/v11'})])
        if config['schema_version'] in {SEPARATED_SCHEMA,'edara.agent-runtime-config/v11'}:
            from .experiment_qualification import MeasurementDefinitionReviewSkill,ExperimentCheckerReviewSkill
            skills.extend([MeasurementDefinitionReviewSkill(workspace,measuring_reviewer),
                           ExperimentCheckerReviewSkill(workspace,measuring_reviewer)])
    # The model-under-test is an explicit, independently budgeted Harness
    # port.  It is never inferred from the research roles and is only built
    # when the frozen run configuration contains a subject_api section.
    subject_port = None
    subject_setting = config.get('subject_api')
    if subject_setting is not None:
        from .subject_api import (LLMSubjectModelPort, SubjectModelCatalog,
                                  subject_api_ports)
        cataloged = isinstance(subject_setting, dict) and 'ports' in subject_setting
        subject_ports = {}
        for name, setting in subject_api_ports(subject_setting):
            subject_ledger_path = Path(setting['ledger_path'])
            subject_ledger_path.parent.mkdir(parents=True, exist_ok=True)
            subject_ledger = LLMBudgetLedger(
                setting['billing_policy'],
                subject_ledger_path,
                allow_monotonic_extension=True,
            )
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
            subject_ports[name] = LLMSubjectModelPort(
                subject_client, identity=setting['identity'], ledger=subject_ledger)
        if cataloged:
            subject_port = SubjectModelCatalog(subject_ports)
        else:
            subject_port = subject_ports['default']
    if subject_port is None:
        return SkillRegistry(skills),policy,tuple(models.values()),network_transport
    return SkillRegistry(skills),policy,tuple(models.values()),network_transport,subject_port


@dataclass
class Runtime:
    store: AgentStateStoreV2
    loop: NativeResearchLoop
    policy: NativePolicyModel
    context: NativeResearchContext
    subject_port: object | None = None
    projections: ProjectionCoordinator | None = None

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
        if self.projections is not None:
            self.projections.close()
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
    allow_source_mismatch=False,
    audit_on_open=True,
    incremental_audit=False,
):
    store = AgentStateStoreV2.open(local_directory(path),codecs=CODECS,validators=VALIDATORS,
        writable=writable,audit_on_open=audit_on_open,
        allow_codec_superset=allow_source_mismatch,
        incremental_audit=incremental_audit)
    source_matches = store._metadata['source_manifest'] == {'runtime_schema':'edara.agent-runtime/v1','package_sources':package_sources()}
    if not source_matches and not allow_source_mismatch:
        store.close()
        raise StateStoreError('Run requires its original frozen package source; no implicit code migration.')
    # Read-only audit/export may inspect historical runs with newer code. The
    # mismatch is exposed to callers so it cannot be mistaken for an
    # executable continuation.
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


def _assemble(store, config, input_refs, context, ports_builder, projection_coordinator=None):
    from edara.llm.client import LLMClient
    workspace = ResearchWorkspaceV2(store,input_refs=input_refs)
    previous = LLMClient._budget_ledger
    try:
        supplied = ports_builder(store,workspace,config,context)
        # Test and Harness builders may provide a fifth, explicit SubjectModelPort.
        # The product builder intentionally does not create one implicitly: a
        # model-under-test must be injected with its own credentials and budget.
        if not isinstance(supplied, (tuple, list)) or len(supplied) not in {4, 5}:
            raise StateStoreError('Port builder must return (registry, policy, models, network[, subject_port]).')
        registry,policy,models,network = supplied[:4]
        subject_port = supplied[4] if len(supplied) == 5 else None
        if subject_port is not None:
            from .subject_api_skills import SubjectAPIBatchExperimentSkill
            registry = registry.extend((SubjectAPIBatchExperimentSkill(workspace, subject_port),))
        loop = NativeResearchLoop(
            store,
            registry=registry,
            model_ports=models,
            network_transport=network,
            research_context=context,
            projection_coordinator=projection_coordinator,
        )
        return Runtime(store, loop, policy, context, subject_port, projection_coordinator)
    except BaseException:
        ledger = LLMClient._budget_ledger
        if ledger is not previous:
            LLMClient.clear_budget()
            if hasattr(ledger,'close'):
                ledger.close()
        raise


def create_run(path, *, topic_path, config, target, basis_path=None, experiment_input_path=None,
               reference_urls=(), checkpoint_path=None, ports_builder=None, projected=False):
    from .research_evidence_skills import build_research_topic_input
    config = validate_config(config,target=target)
    if checkpoint_path is not None and (
        basis_path is not None or experiment_input_path is not None
    ):
        raise StateStoreError(
            'Research checkpoint cannot be combined with legacy basis or experiment input.'
        )
    if experiment_input_path is not None and (basis_path is not None or target != 'exploratory-experiment'
            or config['schema_version'] not in {'edara.agent-runtime-config/v8','edara.agent-runtime-config/v9','edara.agent-runtime-config/v10','edara.agent-runtime-config/v11'}):
        raise StateStoreError('Reviewed-design input requires the explicit grouped exploration format and no basis argument.')
    path = local_directory(path,must_exist=False)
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
    projections = None
    runtime = None
    try:
        store = AgentStateStoreV2.create(path,codecs=CODECS,validators=VALIDATORS,
            source_manifest={'runtime_schema':'edara.agent-runtime/v1','package_sources':package_sources()})
        if projected:
            science, context_projection = create_projection_stores(path)
            projections = ProjectionCoordinator(store, science, context_projection)
            context.bind_projection(context_projection)
        (path/'inputs').mkdir()
        with (path/'inputs'/'topic.md').open('xb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        input_ref = store.put_object('research_artifact',topic)
        basis_ref = None
        experiment_input_ref = None
        experiment_proof_ref = None
        if target == 'exploratory-experiment':
            from .exploration_basis import validate_exploration_basis
            if experiment_input_path is not None:
                from .experiment_input import validate_bundle, bundle_read
                import gzip
                packed = _checked_path(Path(experiment_input_path)).read_bytes()
                captured = validate_bundle(json.loads(gzip.decompress(packed) if packed.startswith(b'\x1f\x8b') else packed))
                if captured['schema_version']=='edara.reviewed-experiment-continuation/v1':
                    raise StateStoreError('Import the complete source package, not a stored continuation projection.')
                if captured['topic_sha256'] != topic['source_sha256']:
                    raise StateStoreError('Reviewed design belongs to another captured topic.')
                if captured['schema_version'] in {'edara.reviewed-experiment-input/v2','edara.reviewed-experiment-input/v3'}:
                    from .experiment_continuation import capture_continuation
                    captured, experiment_proof_ref = capture_continuation(store,captured)
                experiment_input_ref = store.put_object('experiment_input', captured)
                basis = bundle_read(captured,captured['roots']['basis'])
            elif basis_path is not None:
                basis = validate_exploration_basis(json.loads(_checked_path(Path(basis_path)).read_text(encoding='utf-8')))
            else:
                # A raw topic is a valid new research start. The legacy basis
                # remains optional for explicit historical continuation.
                basis = None
            if basis is not None:
                if basis['topic_sha256'] != topic['source_sha256']:
                    raise StateStoreError('Exploration basis belongs to another captured topic.')
                basis_ref = store.put_object('research_artifact', basis)
        runtime = _assemble(store, config, [input_ref], context,
                            ports_builder or build_live_ports, projections)
        capsule = lambda content:store.put_blob('run_capsule',CAPSULE_SCHEMA,content).as_dict()
        registry = runtime.loop.registry
        root = dict(objective=topic['topic'],constraints=sorted(config['research']['constraints']),
            uncertainties=sorted(config['research']['uncertainties']),stop_conditions=['Deliver the independently checked target or an explicit pause.'],
            created_at=now(),initial_input_capsules=[input_ref.as_dict()],hard_budget=config['hard_budget'],
            permission_ceiling=dict(credential_access=True,external_execution=target=='exploratory-experiment',filesystem_read=True,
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
        if basis_ref is not None:
            store.commit(store.head(), CommitBatch((StateUpdate('research_artifacts',basis_ref.sha256,basis_ref),
                StateUpdate('exploration_basis','current',basis_ref)), (basis_ref,), reason='exploration_basis_imported'))
        if experiment_input_ref is not None:
            store.commit(store.head(), CommitBatch((StateUpdate('experiment_inputs','current',experiment_input_ref),),
                tuple(r for r in (experiment_input_ref,experiment_proof_ref) if r is not None), reason='reviewed_experiment_input_captured'))
        runtime.loop.initialize_control(created_at=now())
        checkpoint = None
        if checkpoint_path is not None:
            from .research_checkpoint import import_checkpoint, load_checkpoint

            checkpoint = load_checkpoint(checkpoint_path)
            if checkpoint['topic_sha256'] != topic['source_sha256']:
                raise StateStoreError('Research checkpoint belongs to another topic.')
            import_checkpoint(store, checkpoint)
        runtime.loop.initialize_plan(created_at=now(), checkpoint=checkpoint)
        if projections is not None:
            projections.sync()
        return runtime
    except BaseException:
        if runtime is not None:
            runtime.close()
        else:
            context.close()
            if projections is not None:
                projections.close()
            if store is not None:
                store.close()
        raise


def resume_run(
    path,
    *,
    ports_builder=None,
    projected=False,
    allow_source_update=False,
):
    store = open_store(
        path,
        writable=True,
        allow_source_mismatch=allow_source_update,
        incremental_audit=True,
    )
    context = None
    projections = None
    runtime = None
    try:
        config = stored_config(store)
        context = create_context(config)
        if projected:
            try:
                science, context_projection = open_projection_stores(path, writable=True)
            except StateStoreError:
                for kind in ('science', 'context'):
                    derived = path / 'control' / kind / 'v1' / f'{kind}.sqlite3'
                    try:
                        derived.unlink()
                    except FileNotFoundError:
                        pass
                science, context_projection = create_projection_stores(path)
            projections = ProjectionCoordinator(store, science, context_projection)
            context.bind_projection(context_projection)
            try:
                projections.sync()
            except StateStoreError:
                from .run_control import control_batch, run_status
                if run_status(store.view(), fast=True)['status'] == 'running':
                    store.commit(store.head(), control_batch(
                        store, status='paused', reason_code='projection_pending',
                        created_at=now()))
                raise
        root = read_task_root(store.view())
        runtime = _assemble(store, config,
                            [ObjectRef.parse(r) for r in root['initial_input_capsules']],
                            context, ports_builder or build_live_ports, projections)
        actual = canonical_json_bytes([s.skill_spec for _,s in sorted(runtime.loop.registry._skills.items())])
        skills_match = store.read_blob(ObjectRef.parse(root['skill_capsule'])) == actual
        if not skills_match and not allow_source_update:
            raise StateStoreError('Resumed registry differs from the frozen Skill specifications.')
        if not store.source_manifest_matches or not skills_match:
            record = {
                'schema_version': 'edara.agent-source-update/v1',
                'previous_source_manifest': store._metadata['source_manifest'],
                'current_source_manifest': {
                    'runtime_schema': 'edara.agent-runtime/v1',
                    'package_sources': package_sources(),
                },
                'previous_skill_capsule_sha256': root['skill_capsule']['sha256'],
                'current_skill_capsule_sha256': hashlib.sha256(actual).hexdigest(),
                'authorized_at': now(),
                'reason': 'operator_resume_after_engineering_failure',
            }
            record_ref = store.put_blob(
                'run_capsule',
                CAPSULE_SCHEMA,
                canonical_json_bytes(record),
            )
            store.commit(
                store.head(),
                CommitBatch((), (record_ref,), reason='source_update_authorized'),
            )
            _requeue_source_update_failure(
                store,
                source_update_ref=record_ref,
            )
        runtime.loop.resume(created_at=now(), verify=False)
        return runtime
    except BaseException:
        if runtime is not None:
            runtime.close()
        else:
            if context is not None:
                context.close()
            if projections is not None:
                projections.close()
            store.close()
        raise
