"""One development case of AI Idea Bench; generation and answer files are separate.

This adapter does not generate scientific prose, select another candidate, execute
experiments, or turn target-paper similarity into a claim of research quality.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from edara.agent.store_v2 import StateStoreError, digest
from evaluation.passage_pilot import freeze

DATASET = 'yanshengqiu/AI_Idea_Bench_2025'
DATASET_REVISION = 'cb12b01afaf1cc96bb5151c7ab4ffdd2eb8aa705'
CODE_REVISION = '4ea6390491a7452118092e170e1e4af6606481ae'
SOURCE_SHA256 = '92a7bb707b9e65ca561c6639e2fcbbab14a2d961656a36e71f560f58fac9c238'
SCHEMA = 'edara.ai-idea-bench-case/v1'
SUBMISSION = 'edara.ai-idea-bench-submission/v2'
SUBMISSION_V3 = 'edara.ai-idea-bench-submission/v3'
SUBMISSION_V4 = 'edara.ai-idea-bench-submission/v4'
SETTING = 'fixed-inspiration-fulltext-selected-proposal'


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise StateStoreError('Missing AI Idea Bench text: ' + field)
    return value.strip()


def prepare_case(source, *, row_offset=0):
    """Project the pinned raw JSON, with no answer-derived topic fallback.

    The first case is physical row zero, not the first row whose index is zero.
    Callers explicitly requesting another development row retain its offset.
    """
    raw = Path(source).read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA256:
        raise StateStoreError('Dataset bytes differ from the pinned public revision.')
    rows = json.loads(raw)
    if type(row_offset) is not int or row_offset < 0 or not isinstance(rows, list) or row_offset >= len(rows):
        raise StateStoreError('AI Idea Bench physical row offset is invalid.')
    row = rows[row_offset]
    summary = row['summary']
    topic = _text(summary.get('revised_topic'), 'summary.revised_topic')
    refs = row['find_cite']['top_references']
    if not isinstance(refs, list) or not refs:
        raise StateStoreError('Fixed inspiration references must be a nonempty list.')
    references = [dict(reference_id=f'inspiration-{i + 1:02d}', title=_text(ref.get('title'), 'reference.title'))
                  for i, ref in enumerate(refs)]
    if len({ref['title'].casefold() for ref in references}) != len(references):
        raise StateStoreError('Fixed inspiration references contain duplicate titles.')
    case_id = f'ai-idea-bench-development-row-{row_offset:04d}'
    public = dict(schema_version=SCHEMA, case_id=case_id, split='development',
        setting=SETTING, topic=topic, references=references,
        source_boundary=dict(allowed_reference_ids=[r['reference_id'] for r in references],
            fulltext_required=True, additional_papers_allowed=False, target_paper_allowed=False))
    designs = summary['method']['targeted_designs_details']
    if not isinstance(designs, list) or not designs:
        raise StateStoreError('Target method designs are missing.')
    private = dict(schema_version=SCHEMA, case_id=case_id, split='development',
        public_sha256=digest(public), row_offset=row_offset, source_index=row['index'],
        dataset=DATASET, dataset_revision=DATASET_REVISION, code_revision=CODE_REVISION,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        target_paper=_text(row.get('target_paper'), 'target_paper'),
        target=dict(Motivation=_text(summary.get('motivation'), 'summary.motivation'),
            Experiment=[{k: _text(d.get(k), 'target design.' + k) for k in ('design_name', 'description')}
                        for d in designs]),
        source_note='Pinned data stores targets in summary; official evaluator expects model_result.')
    return public, private


def validate_case_pair(public, private):
    if (set(public) != {'schema_version', 'case_id', 'split', 'setting', 'topic', 'references', 'source_boundary'}
            or public.get('schema_version') != SCHEMA or private.get('schema_version') != SCHEMA
            or public.get('split') != 'development' or private.get('split') != 'development'
            or public.get('setting') != SETTING or public['case_id'] != private.get('case_id')
            or digest(public) != private.get('public_sha256')):
        raise StateStoreError('Generation case and isolated answer binding differ.')
    if any(set(r) != {'reference_id', 'title'} for r in public['references']):
        raise StateStoreError('Generation references contain private or unrecognized fields.')


def save_case(source, public_root, private_root, *, row_offset=0):
    public_root, private_root = Path(public_root).resolve(), Path(private_root).resolve()
    if (public_root == private_root or public_root in private_root.parents or private_root in public_root.parents):
        raise StateStoreError('Generation and evaluation directories must be separate siblings, not nested.')
    public, private = prepare_case(source, row_offset=row_offset)
    freeze(public_root/'case.json', public)
    freeze(private_root/'answer.json', private)
    return public, private


def bind_fulltexts(public, materials):
    """Explicitly bind only the named inspiration papers; never fetch implicitly.

    Each supplied local file needs a source URL and an operator-checked title.
    Metadata matching is provenance, not proof of a paper's scientific claims.
    """
    expected = {r['reference_id']: r for r in public['references']}
    if (not isinstance(materials, list) or len(materials) != len(expected)
            or {m.get('reference_id') for m in materials} != set(expected)):
        raise StateStoreError('Every fixed inspiration paper needs exactly one fulltext; no extras.')
    result = []
    for material in materials:
        rid = material['reference_id']
        if material.get('title') != expected[rid]['title']:
            raise StateStoreError('Fulltext title differs from the fixed reference.')
        path = Path(material['path']).resolve()
        data = path.read_bytes()
        if not data:
            raise StateStoreError('Empty inspiration fulltext.')
        result.append(dict(reference_id=rid, title=material['title'], path=str(path),
            source_url=_text(material.get('source_url'), 'fulltext.source_url'),
            sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data)))
    return dict(schema_version='edara.ai-idea-bench-fulltexts/v1',
        public_sha256=digest(public), references=sorted(result, key=lambda r:r['reference_id']))


ANCHOR_FIELDS = ('research_question', 'constraints', 'non_goals', 'success_conditions', 'uncertainties', 'gap')
CANDIDATE_FIELDS = ('mechanism', 'intervention', 'observable_prediction', 'falsification_rule',
                    'rival_explanation', 'scope', 'assumptions', 'unknowns', 'material_uses', 'interactions')
METHOD_FIELDS = ('mechanism', 'inputs', 'outputs', 'intervention_location', 'baseline_difference',
                 'formalism', 'excluded_complexity', 'preparation_requirements')
# Scientific experiment fields are preserved, control-plane bindings are removed.
PLAN_METADATA = {'schema_version', 'plan_id', 'candidate_sha256', 'method_sha256',
                 'source_state_ref', 'scope_state_ref_sha256', 'policy_view_sha256', 'evidence_view_sha256',
                 'comparison_sha256'}
SOURCE_FIELDS = ('evidence_id', 'target_atom_id', 'relation', 'source_statement', 'source_quote')
ATOM_FIELDS = ('mechanism', 'condition', 'expected_effect', 'source_quote', 'source_clause', 'limitation_notes')
STATEMENT_FIELDS = ('statement_id', 'candidate_id', 'chunk_id', 'char_start', 'char_end', 'qualifiers')


def project_source_evidence(evidence_view):
    """Copy source-bearing fields only; no Review, selection, or acceptance labels.

    Atom assertions, source statements and relations remain claims to inspect;
    only quoted passages are presented as quotations. Missing v5 context stays
    explicitly unavailable rather than becoming an empty list of limitations.
    """
    rows = []
    for item in evidence_view.get('evidence', []):
        row = {k: deepcopy(item[k]) for k in SOURCE_FIELDS}
        context = item.get('source_context')
        row['atom'] = (None if context is None else dict(atom_id=context['atom']['atom_id'],
            **{k: deepcopy(context['atom']['technical_atom'][k]) for k in ATOM_FIELDS
               if k in context['atom']['technical_atom']}))
        row['statement_context'] = (None if context is None else
            {k: deepcopy(context['statement'][k]) for k in STATEMENT_FIELDS})
        rows.append(row)
    return dict(schema_version='edara.ai-idea-bench-source-evidence/v1', entries=rows,
        boundary='Only supplied excerpts and extracted assertions are available. '
                 'Relations and atom assertions are proposed interpretations, not independent truth labels.')


def project_packet_unchecked(packet):
    """Pure projection for tests/inspection ONLY; its result is not a submission.

    Provenance is established exclusively by build_submission's native loader.
    No LLM rewrites or fills missing fields during benchmark export.
    """
    materials = packet['materials']
    anchor, candidate = materials['anchor'], materials['candidate']
    motivation = dict(anchor={k: deepcopy(anchor[k]) for k in ANCHOR_FIELDS if k in anchor},
        hypothesis={k: deepcopy(candidate[k]) for k in CANDIDATE_FIELDS if k in candidate})
    experiment = dict(method={k: deepcopy(materials['method'][k]) for k in METHOD_FIELDS if k in materials['method']},
        experiment_plan={k: deepcopy(v) for k,v in materials['experiment_plan'].items() if k not in PLAN_METADATA})
    return dict(validation='unchecked_projection', Motivation=motivation, Experiment=experiment,
        source_evidence=project_source_evidence(materials['evidence_view']))


def build_submission(view):
    """Load current native completion and verified materials; never trust a JSON export."""
    from edara.agent.proposal_delivery import load_packet
    packet = load_packet(view)
    completion = packet['completion']
    if (completion['schema_version'] not in {'edara.research-proposal-completion/v1', 'edara.research-proposal-completion/v2'}
            or completion['verdict'] != 'research_proposal_reviewed'
            or completion['review_status'] not in {'accepted', 'open_issues'}
            or completion['experiment_status'] != 'not_run'):
        raise StateStoreError('A reviewed research proposal without executed experiments is required.')
    projected = project_packet_unchecked(packet)
    composition = completion['schema_version'] == 'edara.research-proposal-completion/v2'
    if composition:
        from edara.agent.proposal_contracts import _digest as artifact_digest
        materials = packet['materials']
        if (materials['candidate']['schema_version'] != 'edara.hypothesis-candidate/v3'
                or materials['experiment_plan']['schema_version'] != 'edara.research-proposal-plan/v2'
                or materials['comparison']['schema_version'] != 'edara.hypothesis-comparison/v2'
                or materials['experiment_plan']['comparison_sha256'] != artifact_digest(materials['comparison'])):
            raise StateStoreError('Composition delivery has an inconsistent native version or comparison binding.')
    submission = dict(schema_version=SUBMISSION_V3 if composition else SUBMISSION, source_state_ref=packet['state_ref'],
        native_packet_sha256=digest(packet), material_refs=completion['material_refs'],
        review_status=completion['review_status'], experiment_status='not_run',
        selected_candidate_id=packet['materials']['candidate']['candidate_id'],
        selection_diagnostic=deepcopy(packet['materials']['comparison']),
        candidate_count=len(packet['materials']['candidates']['candidates']),
        output=dict(Motivation=projected['Motivation'], Experiment=projected['Experiment']),
        source_evidence=projected['source_evidence'],
        evaluation_unit='selected_complete_proposal', best_of_two=False,
        boundary='Internal comparison is a selection record, not an external best-of-two score.')
    if composition:
        submission['comparison_sha256'] = materials['experiment_plan']['comparison_sha256']
    from evaluation.proposal_response_diagnostics import development_context
    context = development_context(view)
    if context['response_recoveries']:
        submission.update(schema_version=SUBMISSION_V4, development_context=context,
            artifact_versions={name: value.get('schema_version') for name, value in packet['materials'].items()
                               if isinstance(value, dict)})
    return submission


def capture_submission(run_root):
    from edara.agent.store_v2 import AgentStateStoreV2
    from edara.agent.runtime_registration import CODECS, VALIDATORS
    with AgentStateStoreV2.open(run_root, codecs=CODECS, validators=VALIDATORS,
            writable=False, audit_on_open=False, allow_codec_superset=True) as store:
        return build_submission(store.view())
