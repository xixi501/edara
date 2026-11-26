"""Explicit AI Idea Bench intake and native startup, separate from KDD IdeaBench.

The source dataset and target identities are preparation-only inputs. Generators
receive the public whitelist and exact inspiration files, never the source row.
"""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path

from .case import load_public_case, CASE_SCHEMA
from .ideabench import publish
from .ideabench_run import initialize_research
from ..domain.contracts import FrameworkError
from ..execution.store import digest
from ..policy.bootstrap import bootstrap
from ..policy.runtime import freeze_runtime_config, load_profile
from ..scout.boundary import FILE as BOUNDARY_FILE, identity_hashes, validate as validate_boundary
from ..topic.service import slug
from ..p1a.document_identity import inspect_document, require_verified

BATCH_SCHEMA = 'edara.aiib-native-batch/v1'
ENTRY_FIELDS = {'source_index', 'case', 'case_sha256', 'documents'}
DOCUMENT_FIELDS = {'reference_id', 'path', 'sha256'}
CAP = 7_000_000


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def within(root, name):
    path = (Path(root) / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(Path(root).resolve()):
        raise FrameworkError('aiib_path_invalid', 'Batch artifacts must stay inside their frozen root')
    return path


def prepare(source, spec_path, papers, output, *, parser_python=None):
    """Publish a selected, hash-bound public batch; this never calls a model."""
    spec = json.loads(Path(spec_path).read_text())
    if set(spec) != {'batch_id', 'dataset_revision', 'source_json_sha256', 'source_url', 'cases'}:
        raise FrameworkError('aiib_selection_invalid', 'Use explicit source provenance and selected cases')
    if sha256(source) != spec['source_json_sha256']:
        raise FrameworkError('aiib_source_changed', 'Official source bytes differ from the pinned release')
    rows = json.loads(Path(source).read_text())
    indexed = {item['index']: item for item in rows}
    if len(indexed) != len(rows):
        raise FrameworkError('aiib_source_invalid', 'Source indices must be unique')
    out = Path(output).resolve()
    entries, boundaries, seen = [], [], set()
    for item in spec['cases']:
        if set(item) != {'source_index', 'target', 'first_public_date', 'date_source'}:
            raise FrameworkError('aiib_selection_invalid', 'Target metadata is preparation-only and explicit')
        index = item['source_index']
        if type(index) is not int or index in seen or index not in indexed:
            raise FrameworkError('aiib_selection_invalid', 'Select existing distinct integer indices')
        seen.add(index)
        row = indexed[index]
        target = item['target']
        if target.get('title') != row['target_paper']:
            raise FrameworkError('aiib_target_mismatch', 'Target identity must match the official row')
        stamp = item['first_public_date']
        first = date(int(stamp), 1, 1) if len(stamp) == 4 else date.fromisoformat(stamp)
        cutoff = (first - timedelta(days=1)).isoformat()
        case_id = 'aiib-' + str(index)
        references, documents, identity_checks = [], [], []
        inspirations = row['find_cite']['top_references']
        if len(inspirations) != 5:
            raise FrameworkError('aiib_source_invalid', 'AIIB input must retain all five official inspirations')
        forbidden = identity_hashes(target)
        for n, ref in enumerate(inspirations, 1):
            reference_id = f'r{n:02d}'
            source_pdf = Path(papers) / str(index) / (reference_id + '.pdf')
            if not source_pdf.read_bytes().startswith(b'%PDF-'):
                raise FrameworkError('aiib_input_invalid', 'Expected the official inspiration PDF')
            if set(identity_hashes({'title': ref['title']})) & set(forbidden):
                raise FrameworkError('aiib_target_leak', 'A seed identifies the held-out target')
            identity = inspect_document(source_pdf, {'title':ref['title']}, python=parser_python)
            require_verified(identity)
            identity_checks.append(identity)
            relative = f'inputs/{case_id}/{reference_id}.pdf'
            destination = within(out, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                if sha256(destination) != sha256(source_pdf):
                    raise FrameworkError('aiib_input_changed', 'Existing frozen seed differs')
            else:
                with destination.open('xb') as stream:
                    stream.write(source_pdf.read_bytes())
            references.append({'reference_id': reference_id, 'title': ref['title'], 'authors': [],
                'doi': None, 'arxiv_id': None, 'version': 'official-distributed', 'pdf_url': reference_id+'.pdf'})
            documents.append({'reference_id': reference_id, 'path': relative, 'sha256': sha256(destination)})
        boundary = {'protocol': 'literature-boundary/v1', 'forbidden_identity_hashes': forbidden,
            'cutoff_date': cutoff, 'seed_document_sha256s': [d['sha256'] for d in documents]}
        validate_boundary(boundary)
        case = {'schema_version': CASE_SCHEMA, 'case_id': case_id, 'split': 'development',
            'setting': 'official-five-inspirations-active-retrieval/v1',
            'topic': row['summary']['revised_topic'], 'references': references, 'source_boundary': boundary}
        relative_case = f'public/{case_id}.json'
        publish(within(out, relative_case), case)
        load_public_case(within(out, relative_case))
        entries.append({'source_index': index, 'case': relative_case, 'case_sha256': digest(case),
                        'documents': documents})
        boundaries.append({'source_index': index, 'cutoff_date': cutoff, 'date_source': item['date_source'],
            'seed_identity_checks': identity_checks,
            'seed_policy': 'Exact official distributed PDFs are separately bound; later revisions within those PDFs are not claimed historically clean.'})
    if not entries:
        raise FrameworkError('aiib_selection_invalid', 'Choose at least one case')
    batch = {'schema_version': BATCH_SCHEMA, 'batch_id': spec['batch_id'],
             'source': {k: spec[k] for k in ('dataset_revision', 'source_json_sha256', 'source_url')},
             'entries': entries, 'boundary_notes': boundaries}
    publish(out / 'batch.json', batch)
    load_batch(out / 'batch.json')
    return batch


def load_batch(path):
    path = Path(path).resolve()
    batch = json.loads(path.read_text())
    if set(batch) != {'schema_version', 'batch_id', 'source', 'entries', 'boundary_notes'} or batch['schema_version'] != BATCH_SCHEMA:
        raise FrameworkError('aiib_batch_invalid', 'Expected a frozen native AIIB batch')
    seen = set()
    for entry in batch['entries']:
        if set(entry) != ENTRY_FIELDS:
            raise FrameworkError('aiib_batch_invalid', 'Unknown entry fields')
        case = load_public_case(within(path.parent, entry['case']))
        if type(entry['source_index']) is not int or case['case_id'] != 'aiib-'+str(entry['source_index']):
            raise FrameworkError('aiib_case_identity_invalid', 'Case identity must bind its official integer index')
        if case['case_id'] in seen or len(case['references']) != 5 or digest(case) != entry['case_sha256']:
            raise FrameworkError('aiib_input_changed', 'Duplicate, incomplete or changed public case')
        seen.add(case['case_id'])
        validate_boundary(case['source_boundary'])
        docs = entry['documents']
        if len(docs) != 5 or [d.get('reference_id') for d in docs] != [r['reference_id'] for r in case['references']]:
            raise FrameworkError('aiib_input_changed', 'Every official inspiration must be bound exactly once')
        for doc in docs:
            if set(doc) != DOCUMENT_FIELDS or sha256(within(path.parent, doc['path'])) != doc['sha256']:
                raise FrameworkError('aiib_input_changed', 'Seed content differs from the frozen manifest')
        if case['source_boundary']['seed_document_sha256s'] != [d['sha256'] for d in docs]:
            raise FrameworkError('aiib_boundary_changed', 'Frozen boundary must bind the exact seed bytes')
    if not seen:
        raise FrameworkError('aiib_batch_invalid', 'An empty batch cannot run')
    return batch


def verify_seed_identities(batch_path, entry, case, config):
    return [require_verified(inspect_document(within(Path(batch_path).parent, document['path']), reference,
                python=(config.get('parser_config') or {}).get('python')))
            for document, reference in zip(entry['documents'], case['references'], strict=True)]


def case_budget(config):
    """A smaller existing R2 allocation may preserve funds after a fresh attempt."""
    amount = config.get('budget_microusd', CAP)
    if type(amount) is not int or not 0 < amount <= CAP:
        raise FrameworkError('aiib_budget_invalid', 'The explicit Topic allocation must be positive and within the case ceiling')
    return amount


def case_config(case, config, *, mode):
    from ..topic.models import STARTUP_CONTRACT, STARTUP_CONTRACTS, LEGACY_STARTUP_CONTRACT
    startup_contract = config.get('startup_contract_version', STARTUP_CONTRACT if mode == 'live' else LEGACY_STARTUP_CONTRACT)
    if startup_contract not in STARTUP_CONTRACTS:
        raise FrameworkError('aiib_config_invalid', 'Unknown startup contract')
    if startup_contract == STARTUP_CONTRACT and config.get('scope_guidance_version') is not None:
        raise FrameworkError('aiib_config_invalid', 'startup-contract/v2 owns its scope prompt')
    rt = config.get('research_tree')
    if rt is not None and not isinstance(rt, dict):
        raise FrameworkError('aiib_config_invalid', 'Frozen native configuration mismatch: research_tree')
    target = (rt or {}).get('completion_target', 'plan_reviewed')
    if not isinstance(target, str) or target not in {'plan_reviewed', 'plan_delivered'}:
        raise FrameworkError('aiib_config_invalid', 'Frozen native configuration mismatch: research_tree')
    if rt is not None and (rt.get('protocol') not in (None, 'tree-pipeline/v2', 'priority-dfs/v1')
                           or not set(rt) <= {'protocol', 'completion_target', 'execution_profile'}):
        raise FrameworkError('aiib_config_invalid', 'Frozen native configuration mismatch: research_tree')
    execution_profile = config.get('execution_profile') or (rt or {}).get('execution_profile') or 'linear_fast'
    expected = {'mode': mode, 'budget_microusd': case_budget(config), 'policy_protocol': 'tree-pipeline/v2',
        'engine': 'tree', 'execution_profile': execution_profile,
        'startup_contract_version': startup_contract,
        'scope_guidance_version': None if startup_contract == STARTUP_CONTRACT else config.get('scope_guidance_version','scope-calibration/v3'),
        'policy_guidance_version':config.get('policy_guidance_version','goal-context/v5'),
        'rubric_policy':config.get('rubric_policy','stage-rubrics/v9'),
        'authorization_scope': 'research_plan',
        'research_tree': {'protocol': 'tree-pipeline/v2', 'completion_target': target},
        'evidence_search_policy': 'idea-first-evidence/v3', 'author_review_routing': 'author-review/v1'}
    for key, value in expected.items():
        if key == 'research_tree':
            continue
        if key in config and config[key] != value:
            raise FrameworkError('aiib_config_invalid', 'Frozen native configuration mismatch: '+key)
    if config.get('literature_boundary') not in (None, case['source_boundary']):
        raise FrameworkError('aiib_config_invalid', 'The source boundary belongs to this exact case')
    return freeze_runtime_config({**config, **expected, 'literature_boundary': case['source_boundary']})


def bootstrap_case(batch_path, entry, root, config, *, mode='live', bootstrap_options=None):
    case = load_public_case(within(Path(batch_path).parent, entry['case']))
    if digest(case) != entry['case_sha256']:
        raise FrameworkError('aiib_input_changed', 'Public case changed before startup')
    config = case_config(case, config, mode=mode)
    if mode == 'live':
        verify_seed_identities(batch_path, entry, case, config)
    base = Path(root).resolve() / 'cases' / case['case_id']
    workspace = base / 'topics' / slug(' '.join(case['topic'].split()))
    marker = base / 'attempt.json'
    if marker.exists() or workspace.exists():
        raise FrameworkError('aiib_attempt_exists', 'A started or sealed case cannot be rerun')
    files = []
    for doc in entry['documents']:
        source = within(Path(batch_path).parent, doc['path'])
        if sha256(source) != doc['sha256']:
            raise FrameworkError('aiib_input_changed', 'Seed changed before startup')
        dest = base / 'inputs' / source.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as stream:
            stream.write(source.read_bytes())
        files.append(dest)
    publish(marker, {'protocol': 'aiib-native-attempt/v1', 'case_sha256': digest(case),
        'source_revision': config.get('source_revision'), 'config': config, 'workspace': str(workspace)})
    options = dict(bootstrap_options or {})
    if options and mode != 'fake':
        raise FrameworkError('aiib_fixture_forbidden', 'Live startup does not accept injected clients')
    if mode == 'live':
        planner_cfg = config.get('topic_model_config') or config.get('author_model_config')
        audit_cfg = config.get('audit_model_config') or config.get('verifier_model_config')
        options.update(planner_profile=load_profile(planner_cfg if planner_cfg is not None else config['topic_model_config']),
                       audit_profile=load_profile(audit_cfg if audit_cfg is not None else config['audit_model_config']))
    start = bootstrap(base / 'topics', case['topic'], files=files, mode=mode,
        budget_microusd=config['budget_microusd'], idempotency_key='aiib-startup:'+case['case_id'],
        scope_guidance_version=config.get('scope_guidance_version'),
        startup_contract_version=config.get('startup_contract_version'),
        idea_portfolio=config.get('idea_portfolio'),
        control_cost_policy=config.get('control_cost_policy'),
        dispatch_deadline_epoch=config.get('dispatch_deadline_epoch'),
        scope_audit_protocol=config.get('scope_audit_protocol'),
        require_supplementary_search=True, evidence_search_policy='idea-first-evidence/v3',
        seed_document_titles={d['sha256']:r['title'] for d,r in zip(entry['documents'],case['references'])},
        planning_context=json.dumps({'source_type':'official_inspiration_pdfs', 'references':case['references']},ensure_ascii=False),
        user_constraints=[
            'Develop a research idea grounded in the five supplied inspiration papers, including motivation, proposed method and a prospective experimental plan.',
            'Authorized public supplementary search and reading must satisfy the frozen identity and publication-date boundary. Exact supplied seed files are bound separately.',
            ('Work ends at a complete prospective Plan, preferring independent qualification. Repair first; only the native recorded closeout may deliver an unqualified design with explicit unresolved defects. Do not execute experiments or claim unperformed results.'
             if config['research_tree']['completion_target'] == 'plan_delivered' else
             'Work ends at an independently reviewed prospective Plan. Do not execute experiments or claim unperformed results.')],
        out_of_scope=['Experiment execution and access to private resources.'], **options)
    publish(base / 'startup-result.json', start)
    publish(workspace / BOUNDARY_FILE, case['source_boundary'])
    if start.get('status') != 'bootstrapped':
        return {'case_id': case['case_id'], 'workspace': str(workspace), 'phase':'bootstrap', **start}
    config = initialize_research(workspace, config, case_id=case['case_id'], contract_version=start['contract_version'],
        seed_hashes=case['source_boundary']['seed_document_sha256s'], artifact_root=base,
        reason='Start the frozen AIIB development case from its exact five official inspiration PDFs.')
    return {'case_id':case['case_id'], 'workspace':str(workspace), 'status':'bootstrapped', 'config':config}
