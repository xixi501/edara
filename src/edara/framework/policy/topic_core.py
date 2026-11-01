"""Topic-derived core membership and exploration over existing R1/R2 evidence.

Scientific records only: execution, ownership, billing and source reads remain
with their existing authorities. Core membership is never an author reference subset.
"""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..execution.read_scope import scoped_read
from . import research_rounds

PROTOCOL = 'topic-core-first-atom/v2'
TABLE = 'policy_topic_core_records'


def initialize(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS policy_topic_core_records (record_id TEXT PRIMARY KEY, round_id TEXT NOT NULL, kind TEXT NOT NULL, target_id TEXT, packet_sha256 TEXT NOT NULL, packet_json TEXT NOT NULL, result_json TEXT NOT NULL, job_id TEXT NOT NULL, call_id TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(job_id,kind))")
    for operation in ('UPDATE','DELETE'):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_topic_core_{operation.lower()} BEFORE {operation} ON policy_topic_core_records BEGIN SELECT RAISE(ABORT,'immutable Topic core fact'); END")


def records(conn, *, round_id=None, kind=None, target_id=None):
    identity = research_rounds.scope_id(conn) if round_id is None else round_id
    if not identity or not has_table(conn, TABLE):
        return []
    where, args = ['round_id=?'], [identity]
    for key, value in (('kind',kind),('target_id',target_id)):
        if value is not None:
            if key == 'kind' and isinstance(value, tuple):
                if not value:
                    return []
                where.append('kind IN (' + ','.join('?' for _ in value) + ')'); args.extend(value)
            else:
                where.append(key+'=?'); args.append(value)
    return [{**r, 'packet':json.loads(r['packet_json']), 'result':json.loads(r['result_json'])}
            for r in rows(conn, 'SELECT * FROM '+TABLE+' WHERE '+' AND '.join(where)+' ORDER BY rowid', tuple(args))]


def _assessment_context(conn, assessment):
    """Expose preserved reviewer prose beside, never inside, its scientific vote."""
    result = dict(assessment['result'])
    if assessment['kind'] == 'core_exploration':
        from .topic_core_contracts import (CoreExplorationAssessment, exploration_coverage_diagnostics,
                                          exploration_unavailable_sources, exploration_origin_refs)
        material = _material(assessment)
        result['coverage_diagnostics'] = exploration_coverage_diagnostics(CoreExplorationAssessment.model_validate(result))
        result['evidence_qualification'] = {
            'origin_material_refs': sorted(exploration_origin_refs(material)),
            'origin_is_independent_replication': False,
            'unavailable_source_refs': sorted(exploration_unavailable_sources(material)),
            'unavailable_sources_are_evidence': False,
        }
    # Most outputs have no annotations. Avoid replaying their potentially large
    # captured responses just to establish that an optional note is absent.
    annotated = row(conn, "SELECT 1 FROM execution_processing WHERE operation_id=? AND status='valid' "
                    "AND (json_type(result_json,'$.metadata.explanatory_annotations')='array' "
                    "OR json_type(result_json,'$.explanatory_annotations')='array') LIMIT 1",
                    (assessment['call_id'],)) if has_table(conn, 'execution_processing') else None
    if annotated:
        from ..execution.correction import consumed_output_receipt
        receipt = consumed_output_receipt(conn, assessment['call_id'])
        notes = receipt.get('metadata', {}).get('explanatory_annotations', [])
        if notes:
            result.update(explanatory_annotations=notes, explanation_operation_id=assessment['call_id'],
                          explanation_processing_id=receipt['processing_id'])
    return result


def saved_output(conn, operation, packet):
    """Identical scientific input consumes the original result, including rejection."""
    return next((r for r in reversed(records(conn,round_id=packet['round_id'],kind=operation))
                 if r['packet_sha256']==packet['packet_sha256']), None)


def _scientific_body(value, packet, contract):
    body = dict(value)
    for key, expected in contract.get('metadata_echoes',{}).items():
        if key not in body or key not in {'packet_id','round_id','core_set_id','core_set_sha256','target_sha256'}:
            continue
        if body[key] != expected or packet.get(key) != expected:
            raise FrameworkError('topic_core_metadata_mismatch','System metadata must match the frozen contract and packet')
        del body[key]
    return body


def unpublished_output(conn, operation, packet):
    """Find one exact round-owned logical output; unresolved output blocks rebuying."""
    from . import topic_core_contracts as contracts
    from ..execution.correction import consumed_output_receipt
    contracts.binding(packet)
    if not has_table(conn,'execution_operations'):
        return None
    matches = []
    for item in rows(conn,'SELECT o.operation_id,o.execution_id,o.request_json FROM execution_operations o '
                     'JOIN calls c ON c.call_id=o.operation_id WHERE c.kind=?',(ROLES[operation],)):
        if research_rounds.execution_round(conn,item['execution_id']) != packet['round_id']:
            continue
        request = json.loads(item['request_json'])
        if json.loads(request.get('user','null')) != packet:
            continue
        if request.get('system') not in {SYSTEMS[operation], LEGACY_SYSTEMS[operation]} or (request.get('output_contract') or {}).get('role') != ROLES[operation]:
            raise FrameworkError('topic_core_output_pending','The original Core output needs explicit contract recovery')
        matches.append((item['operation_id'],request['output_contract']))
    if not matches:
        return None
    if len(matches) != 1:
        raise FrameworkError('topic_core_output_ambiguous','Multiple original Core outputs require explicit reconciliation')
    call_id, contract = matches[0]
    validator = {'paper_selection':contracts.validate_selection,'core_sources_draft':contracts.validate_core_sources,
                 'core_sources_review':contracts.validate_core_sources_review,'core_draft':contracts.validate_core_set,
                 'core_review':contracts.validate_core_review,'core_exploration':contracts.validate_exploration}[operation]
    local_recovery = False
    try:
        try:
            receipt = consumed_output_receipt(conn,call_id)
        except FrameworkError as error:
            if error.code not in {'output_not_processed', 'operation_not_processed'}:
                raise
            # An accepted paid correction remains authoritative. A missing
            # child receipt must never fall back to the original opinion.
            from ..execution.correction import PROTOCOL as correction_protocol
            if row(conn, "SELECT 1 FROM execution_processing WHERE operation_id=? AND status='valid' "
                   "AND processor_version LIKE ? LIMIT 1", (call_id, correction_protocol + ':%')):
                raise
            from ..execution.output import _preview_recovery
            receipt = _preview_recovery(conn, call_id)
            if receipt['status'] != 'ready':
                raise error
            local_recovery = True
        result = validator(_scientific_body(receipt['result'],packet,contract),packet).model_dump(mode='json')
    except (FrameworkError,ValueError) as error:
        from ..execution.shape_recovery import preview as shape_preview
        shape = shape_preview(conn, call_id)
        if shape and shape['status'] == 'available_to_original_consumer':
            return {'call_id': call_id, 'round_id': packet['round_id'], 'schema_recovery_required': True,
                    'model_calls_required': shape['model_calls_required'], 'error': str(error)}
        if operation == 'core_review':
            from ..execution.correction import _origin
            try:
                _,effective,proof,_ = _origin(conn,call_id)
                if (proof.get('completion_authority') or {}).get('automatic'):
                    return {'call_id':call_id,'round_id':packet['round_id'],'model_calls_required':effective.correction_policy.max_attempts,
                            'review_completion_required':True,'error':str(error)}
            except FrameworkError:
                pass
        raise FrameworkError('topic_core_output_pending','Original Core output '+call_id+' requires recovery: '+str(error)) from error
    return {'call_id':call_id,'result':result,'round_id':packet['round_id'],'model_calls_required':0,
            'local_recovery_required':local_recovery}


def _review_for(conn, draft):
    """Do not buy another vote for unchanged rejected content and source scope."""
    values = records(conn,round_id=draft['round_id'],kind=('core_draft','core_review'))
    same = {r['record_id'] for r in values if r['kind']=='core_draft' and r['result']==draft['result']
            and all(_material(r).get(k)==_material(draft).get(k)
                    for k in ('atoms','sources','paper_selection','core_sources','core_portfolio'))}
    return next((r for r in reversed(values) if r['kind']=='core_review' and r['target_id'] in same),None)


def source_policy(conn, round_id=None):
    return research_rounds.source_selection_policy(conn, round_id=round_id)


def _source_review_for(conn, draft):
    values = records(conn, round_id=draft['round_id'], kind=('core_sources_draft','core_sources_review'))
    same = {r['record_id'] for r in values if r['kind']=='core_sources_draft'
            and r['result']==draft['result']
            and all(_material(r).get(key)==_material(draft).get(key)
                    for key in ('candidates','paper_selection','source_selection_policy','source_equivalences','source_recovery'))}
    return next((r for r in reversed(values) if r['kind']=='core_sources_review'
                 and r['target_id'] in same), None)


def approved_sources(conn, *, round_id=None):
    values = records(conn, round_id=round_id, kind=('core_sources_draft','core_sources_review'))
    drafts = {r['record_id']:r for r in values if r['kind']=='core_sources_draft'}
    for review in reversed(values):
        if review['kind']=='core_sources_review' and review['status']=='accepted' and review['target_id'] in drafts:
            return {**drafts[review['target_id']], 'review':review}
    return None


def approved_set(conn, *, round_id=None, core_set_id=None):
    values = records(conn, round_id=round_id, kind=('core_draft','core_review'))
    drafts = {r['record_id']:r for r in values if r['kind']=='core_draft'}
    active = None
    for review in values:
        if review['kind']=='core_review' and review['status']=='accepted' and review['target_id'] in drafts:
            draft = drafts[review['target_id']]
            recovery = _material(draft).get('core_recovery')
            if recovery:
                activated = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
                                ('core-set-activation:' + draft['record_id'],)) if has_table(conn, 'execution_commands') else None
                if not active or recovery['previous_core_set_id'] != active['record_id'] or not activated:
                    continue
                fact = json.loads(activated['result_json'])
                if fact['review_id'] != review['record_id'] or fact['core_set_id'] != draft['record_id']:
                    raise FrameworkError('core_revision_binding', 'Activation differs from its independently accepted revision')
            elif active:
                continue
            active = {**draft, 'review': review}
            if core_set_id == active['record_id']:
                return active
    return active if core_set_id is None else None


def _latest(conn, kind, *, round_id=None, target_id=None):
    values = records(conn, round_id=round_id, kind=kind, target_id=target_id)
    return values[-1] if values else None


def _members(core):
    return [x for x in core['result']['items'] if x['role']=='core']


def _material(core):
    return core['packet']['review_packet']['artifact']


def _target(conn, core, atom_id):
    from .atom_evidence import atom_binding
    expected = next((a for a in _material(core)['atoms'] if a['atom_id']==atom_id), None)
    actual = atom_binding(conn,atom_id)
    if not expected or expected['content_hash']!=actual['atom_sha256']:
        raise FrameworkError('topic_core_source_changed','A frozen core source no longer matches its admitted content')
    return actual


def _topic(conn):
    from ..research.service import ResearchService
    saved = ResearchService(conn).current_contract()
    if not saved:
        raise FrameworkError('topic_contract_required','A Topic contract is required')
    value = saved['payload']
    return {'topic':value['topic'],'questions':value['questions'],
            'scope_rq_ids':value['scope_rq_ids'],'required_rq_ids':value['scope_rq_ids']}


def _core_portfolio(conn):
    from . import research_scope
    scope = research_scope.current(conn)
    if scope is None:
        return None
    return {'protocol': scope['protocol'],
            'target_min_core_atoms': scope['target_min_core_atoms'],
            'max_core_atoms': scope['max_core_atoms']}


def _scope_sources(sources, atoms):
    # Exact quoted sections plus a complete directory. Never present this window
    # as whole-paper reading; additional sections remain on existing read Offers.
    selected = {a.get('section_id') for a in atoms}
    result = []
    for source in sources:
        sections = source.get('sections',[])
        directory = [{k:x[k] for k in ('section_id','title','text_sha256') if k in x} for x in sections]
        result.append({**source,'sections':[x for x in sections if x.get('section_id') in selected],
            'read_scope':{'kind':'quoted_source_sections','section_directory':directory,
                          'included_section_ids':[x['section_id'] for x in sections if x.get('section_id') in selected],
                          'original_scope':source.get('read_scope'), 'whole_paper_read':False}})
    return result


def topic_search(conn):
    from .search_obligations import topic_state
    return topic_state(conn)


@scoped_read
def action_packet(conn, operation, target_id=None):
    from . import topic_core_contracts as contracts
    from . import topic_core_materials as materials
    from .search_obligations import current_policy
    identity = research_rounds.scope_id(conn)
    if not identity or current_policy(conn)!=PROTOCOL:
        raise FrameworkError('topic_core_round_required','Use the explicit Topic-core research round')
    if not topic_search(conn)['completed']:
        raise FrameworkError('topic_search_required','Complete this round ordinary Topic retrieval first')
    core = approved_set(conn,round_id=identity)
    policy = source_policy(conn,identity)
    source_selection = approved_sources(conn,round_id=identity) if policy else None
    topic = _topic(conn)
    if operation=='paper_selection':
        if core or source_selection:
            raise FrameworkError('topic_core_frozen','The core portfolio is frozen for this round')
        candidates = materials.selection_candidates(conn,identity)
        if not candidates:
            raise FrameworkError('topic_candidates_required','No retrieved or explicitly carried source candidates')
        return contracts.build_packet(kind=operation,topic=topic,round_id=identity,candidates=candidates)
    selection = _latest(conn,'paper_selection',round_id=identity)
    if not selection:
        raise FrameworkError('topic_paper_selection_required','Freeze explicit paper dispositions first')
    if operation in {'core_sources_draft','core_sources_review'}:
        if not policy:
            raise FrameworkError('topic_core_source_policy_required','Freeze the authorized source-selection policy before using this operation')
        recovery = materials.source_recovery(conn,identity,source_selection)
        if core or source_selection and not recovery:
            raise FrameworkError('topic_core_sources_frozen','Accepted core sources stay bound for the round')
        latest = _latest(conn,'core_sources_draft',round_id=identity)
        feedback = _source_review_for(conn,latest) if latest else None
        pending_recovery = bool(latest and recovery and
            _material(latest).get('source_recovery',{}).get('previous_draft_id') == source_selection['record_id'])
        if recovery:
            if operation == 'core_sources_draft' and (recovery['status'] != 'revision_available'
                    or pending_recovery and not feedback):
                raise FrameworkError('source_recovery_unavailable','Review the pending proposal or inspect the exhausted source recovery boundary')
            if operation == 'core_sources_review' and not pending_recovery:
                raise FrameworkError('topic_core_sources_draft_required','Propose a replacement before independent Review')
        context = {'packet':selection['packet'],'result':selection['result']}
        if operation=='core_sources_draft':
            reviewed_draft = next((r for r in records(conn,round_id=identity,kind='core_sources_draft')
                                   if feedback and r['record_id']==feedback['target_id']),latest)
            return contracts.build_packet(kind=operation,topic=topic,round_id=identity,
                paper_selection=context,source_selection_policy=policy,
                source_equivalences=materials.source_equivalences(conn,identity),
                source_recovery=recovery['context'] if recovery else None,
                source_revision_context={**reviewed_draft,'review':feedback} if feedback and feedback['status']=='needs_revision' and
                    _material(latest).get('paper_selection',{}).get('packet_sha256')==selection['packet_sha256'] else None)
        if not latest or target_id and target_id!=latest['record_id']:
            raise FrameworkError('topic_core_sources_draft_required','Review the exact current source proposal')
        if feedback:
            raise FrameworkError('topic_core_sources_review_unchanged','Revise the rejected scientific selection before another independent Review')
        return contracts.build_packet(kind=operation,topic=topic,round_id=identity,
            paper_selection=context,source_selection_policy=policy,core_sources=latest)
    if policy and not source_selection:
        raise FrameworkError('topic_core_sources_review_required','Independent source selection must pass before Core formation')
    if operation=='core_draft':
        from . import core_revision
        recovery = core_revision.context(conn, core) if core else None
        if core:
            pending = core_revision.pending(conn, core)
            if not recovery or recovery['remaining_proposals'] <= 0 or pending and not _review_for(conn, pending):
                raise FrameworkError('topic_core_frozen','Review the pending revision or retain the accepted portfolio at this boundary')
        material = materials.selection_materials(conn,identity,selection['packet'],selection['result'],core_sources=source_selection)
        if material['pending_refs'] or not material['atoms']:
            raise FrameworkError('topic_source_reading_required','Read and extract the accepted sources before core selection')
        previous = _latest(conn,'core_draft',round_id=identity)
        feedback = _review_for(conn,previous) if previous else None
        revision = None
        if feedback and not core:
            reviewed = next(r for r in records(conn,round_id=identity,kind='core_draft') if r['record_id']==feedback['target_id'])
            if {a['atom_id'] for a in material['atoms']} == {a['atom_id'] for a in _material(reviewed)['atoms']}:
                revision = {'round_id':identity,'previous_core_set_id':reviewed['record_id'],
                            'previous_draft':reviewed['result'],'review':feedback['result']}
        return contracts.build_packet(kind=operation,topic=topic,round_id=identity,
            atoms=material['atoms'],sources=_scope_sources(material['sources'],material['atoms']),
            paper_selection={'packet':selection['packet'],'result':selection['result']}, revision_context=revision,
            core_sources=source_selection,source_selection_policy=policy,
            core_portfolio=_core_portfolio(conn), core_recovery=recovery)
    from .core_revision import pending as pending_revision
    draft = (pending_revision(conn, core) or core) if core else _latest(conn,'core_draft',round_id=identity)
    if not draft or target_id and operation=='core_review' and target_id!=draft['record_id']:
        raise FrameworkError('topic_core_draft_required','Review the exact current core proposal')
    if operation=='core_review':
        if core and draft['record_id'] == core['record_id']:
            raise FrameworkError('topic_core_frozen','An accepted core review is not resampled')
        material = _material(draft)
        if _review_for(conn,draft):
            raise FrameworkError('topic_core_review_unchanged','The exact proposal and material already have an independent Review; revise or add evidence')
        frozen_selection = material.get('paper_selection')
        if frozen_selection and frozen_selection['packet_sha256'] != selection['packet_sha256']:
            raise FrameworkError('topic_core_selection_changed','Propose a core set using the current paper selection before Review')
        for atom in material['atoms']:
            _target(conn,draft,atom['atom_id'])
        if has_table(conn,'execution_operations'):
            for old in rows(conn,"SELECT request_json FROM execution_operations WHERE json_extract(request_json,'$.output_contract.role')='topic_core_review' ORDER BY rowid"):
                original=json.loads(json.loads(old['request_json'])['user'])
                if original.get('round_id')==identity and original.get('core_set_id')==draft['record_id']:
                    contracts.binding(original)
                    return original  # An unfinished historical Review keeps its original packet and prompt.
        return contracts.build_packet(kind=operation,topic=topic,round_id=identity,
            atoms=material['atoms'],sources=material['sources'],
            core_set={'core_set_id':draft['record_id'],'draft':draft['result']},
            paper_selection={'packet':selection['packet'],'result':selection['result']} if frozen_selection else None,
            core_sources=source_selection,source_selection_policy=policy,
            core_portfolio=_core_portfolio(conn), core_recovery=material.get('core_recovery'))
    if operation=='core_exploration':
        if not core or target_id not in {x['atom_id'] for x in _members(core)}:
            raise FrameworkError('topic_core_member_required','Assess an independently selected core, not any newly extracted unit')
        target = _target(conn,core,target_id)
        trace = materials.exploration_materials(conn,identity,target)
        material = _material(core)
        return contracts.build_packet(kind=operation,topic=topic,round_id=identity,
            atoms=material['atoms'],sources=material['sources'],
            core_set={'core_set_id':core['record_id'],'draft':core['result']},target=target,exploration=trace,
            core_portfolio=_core_portfolio(conn))
    raise FrameworkError('topic_core_action_invalid','Unknown evidence-organization operation')


SYSTEMS = {
'core_sources_draft': """Select this round's core SOURCE PAPERS from every supplied candidate using Topic relevance,
technical approach coverage and redundancy. Existing paper_selection decisions are preserved relevance history, not core membership.
Return a compact selection: include every selected core source with its reason, technical approach and scoped question coverage.
You may explicitly list a few auxiliary/reserve sources when that explains the choice; do not reclassify the whole candidate pool.
Unlisted candidates retain their original paper_selection dispositions as unselected material; omission is not a rejection.
Select one to the frozen max_sources (never above twelve) papers; use fewer when coverage needs fewer. Never fill a quota, take the first twelve,
favor already processed papers, or reserve a slot for original/seed inputs. A selected seed counts within the same twelve.
Do not favor processing progress or an imagined Idea. When source_recovery is present, exclude its unavailable
sources from core membership and choose alternatives from the remaining pool, or use fewer sources with explicit
coverage gaps. Access failure is a technical constraint, never a scientific rejection. Preserve the old selection history.
All unselected papers remain available for later target-specific evidence searches; they need not be read before CoreDraft.
State unresolved coverage gaps. This is a paper limit, never an atom limit or a cap on later supplementary sources.
If revising, address the original independent findings with concrete changes; never resample an unchanged rejection.""",
'core_sources_review': """Independently review the frozen core SOURCE PAPER proposal using only this system-built ReviewPacket.
Compare the selection against the entire supplied candidate pool for Topic relevance, technical coverage, redundancy and the paper bound.
All four criteria must explicitly cover each selected core source; cite other candidates only when useful to explain comparisons.
Do not repeat every candidate identity or reissue every original relevance disposition. Do not accept the first sources or processed ones.
Seed/original input is not automatically core and counts if selected. Do not require exactly twelve; reject unjustified filler.
Check that unselected relevant papers remain available under their original dispositions and that technical gaps are disclosed.
For source_recovery, review the replacement or reduced selection against the recorded access constraints;
do not waive scientific coverage because a source is unavailable, and never require users to procure papers.
Return accepted only if the selected set is scientifically justified; otherwise needs_revision with actionable findings.
This source-selection acceptance does not accept atoms, CoreSet semantics, evidence relations or scientific sufficiency.""",
'paper_selection': """Assess this round's source candidates against the supplied Topic and research questions.
Return one disposition per candidate: accepted for primary reading, supporting, rejected, or deferred,
with explicit reasons and limitations. Metadata selection is not source reading or scientific acceptance.
Keep a defensible breadth of relevant technical approaches; do not anticipate an Idea or inherit a past research direction.
Use only the supplied candidate identities. Do not omit tail candidates or invent a fixed paper/core count.""",
'core_draft': """Propose the Topic-derived core technical-atom portfolio from this frozen source material.
Classify every supplied atom as core/supporting/context/excluded, with reasons and question coverage.
Use structured assertion equality only as a deduplication hint. Semantic merges require explicit equivalent mechanisms,
conditions and measurement; preserve member conditions and exclude only duplicate members, keeping their provenance.
Select a nonempty, nonredundant core set covering the Topic's relevant technical approaches, not an already imagined Idea.
Disclose coverage gaps and target-biased or incomplete source extraction. Do not silently cap the number of cores.
Core membership is a research role, not a new evidence relation type.""",
'core_review': """Independently review the proposed Topic core portfolio using only this system-built ReviewPacket.
Evaluate source semantics, units/conditions, Topic relevance, deduplication and coverage. Check every candidate disposition
and every selected core against the corresponding quoted source. Literal quote/fidelity checks do not establish semantic support.
A selective target-driven extraction is not a complete unbiased reading; require more reading if important technical material is absent.
Reject unjustified core narrowing, discarded conditions, guessed units or semantic merges without evidence.
Return accepted only when all findings pass; otherwise needs_revision with actionable findings. Do not resample a valid rejection.""",
'core_exploration': """Independently assess the exploration of this one frozen core using its exact search/read/relation receipts.
Consider the technical source, development/variants and applicability boundaries, and all support, contradiction, boundary and extension results.
These remain the four relation types; neither all four types nor a fixed number of rounds is required.
A source-fidelity review, query completion, round limit or new paper count is not scientific sufficiency.
Use sufficient only for a justified, appropriately qualified evidence basis. Use gap only after reasonable completed exploration,
state the unresolved question and what must NOT be asserted as established; a gap may motivate a prospective Idea.
Use needs_more for scientifically incomplete exploration and technical_wait for unresolved necessary work or unknown delivery.
Do not hide negative/insufficient assessments or confuse shared data with independent replication. Never claim experiments occurred."""}


LEGACY_SYSTEMS = dict(SYSTEMS)
LEGACY_CORE_REVIEW_SYSTEM = SYSTEMS['core_review']
SYSTEMS['core_draft'] += '\nWhen core_recovery is present, propose a changed portfolio within the same Topic and research questions. Explain retained, replaced and removed cores, disclose every uncovered question, and distinguish exhausted access or recovery from scientific refutation. Do not submit the unchanged portfolio or reset its research allowances.'
SYSTEMS['core_exploration'] += '\nThe system binds every executed target query in exploration. Evaluate that entire scope and every candidate disposition, including queries you do not explicitly cite. Query IDs are optional explanatory references, not a second execution manifest. Scientific facts still require valid original source and independent relation references.'
SYSTEMS['core_exploration'] += '\nThe target atom_id is bound by the system; you may omit that echo and focus on the scientific judgment.'
SYSTEMS['core_review'] += '\nUse the system-built review_checklist: return explicit source_semantics and unit_conditions findings for every selected core, with its corresponding source material; cover every candidate disposition and both portfolio criteria. For qualitative claims, check applicability boundaries without inventing numerical units.'

ROLES = {kind:'topic_'+kind for kind in SYSTEMS}


def record_output(conn, *, operation, packet, result, job_id, call_id):
    from . import topic_core_contracts as contracts
    from ..execution.context import require_job
    from ..execution.operations import OperationService
    context = require_job(conn,job_id,publish=True)
    identity = research_rounds.execution_round(conn,context['execution_id'])
    if identity!=research_rounds.active_id(conn) or identity!=packet['round_id']:
        raise FrameworkError('research_round_inactive','Core publication belongs to its active owned round')
    contracts.binding(packet)
    original = OperationService(conn).get(call_id) if call_id else None
    if not original or not original.get('raw'):
        raise FrameworkError('topic_core_receipt_required','Core decisions require their captured R2 model operation')
    request = original['request']
    if research_rounds.execution_round(conn,original['execution_id'])!=identity or json.loads(request['user'])!=packet:
        raise FrameworkError('topic_core_receipt_mismatch','The captured model request does not bind this round and packet')
    contract=request.get('output_contract') or {}
    if contract.get('role')!=ROLES[operation]:
        raise FrameworkError('topic_core_receipt_mismatch','The captured model role differs from this decision')
    from ..execution.correction import consumed_output_receipt
    receipt=consumed_output_receipt(conn,call_id,job_id=job_id)
    validator = {'paper_selection':contracts.validate_selection,'core_sources_draft':contracts.validate_core_sources,
                 'core_sources_review':contracts.validate_core_sources_review,'core_draft':contracts.validate_core_set,
                 'core_review':contracts.validate_core_review,'core_exploration':contracts.validate_exploration}[operation]
    try:
        validated=validator(_scientific_body(result,packet,contract),packet).model_dump(mode='json')
    except FrameworkError as error:
        if (operation == 'core_draft' and error.code == 'revision_no_progress' and
                _scientific_body(result,packet,contract) == _scientific_body(receipt['result'],packet,contract)):
            from .core_revision import reject_unchanged
            reject_unchanged(conn, packet, call_id, job_id)
        raise
    consumed=validator(_scientific_body(receipt['result'],packet,contract),packet).model_dump(mode='json')
    if validated!=consumed:
        raise FrameworkError('topic_core_output_mismatch','Core scientific fields differ from the verified consumed output')
    prior = row(conn,'SELECT * FROM '+TABLE+' WHERE job_id=? AND kind=?',(job_id,operation)) if has_table(conn,TABLE) else None
    if prior:
        if prior['call_id']!=call_id or prior['packet_sha256']!=packet['packet_sha256'] or json.loads(prior['result_json'])!=validated:
            raise FrameworkError('topic_core_idempotency_conflict','The saved core operation owns its exact original inputs and output')
        return {'record_id':prior['record_id'],'status':prior['status'],'round_id':identity,'replayed':True}
    target = packet.get('core_sources_id') if operation=='core_sources_review' else packet.get('core_set_id') if operation=='core_review' else packet['review_packet']['artifact']['target']['atom_id'] if operation=='core_exploration' else None
    if packet != action_packet(conn,operation,target):
        raise FrameworkError('topic_core_scope_changed','The captured packet must match the actual system-built scientific scope')
    if operation in {'core_sources_review','core_review','core_exploration'}:
        draft = _latest(conn,'core_sources_draft' if operation=='core_sources_review' else 'core_draft',round_id=identity,target_id=None)
        if operation in {'core_sources_review','core_review'} and draft and draft['call_id']==call_id:
            raise FrameworkError('topic_core_review_not_independent','Independent Review must use a different captured operation')
    target = packet.get('core_sources_id') if operation=='core_sources_review' else packet.get('core_set_id') if operation=='core_review' else packet['review_packet']['artifact']['target']['atom_id'] if operation=='core_exploration' else None
    status = validated.get('verdict','recorded')
    identity_key = ('core-set-' if operation=='core_draft' else 'core-record-')+digest([identity,operation,packet['packet_sha256'],validated])[:32]
    initialize(conn)
    with transaction(conn):
        previous = row(conn,'SELECT * FROM '+TABLE+' WHERE job_id=? AND kind=?',(job_id,operation))
        if previous:
            if previous['record_id']!=identity_key:
                raise FrameworkError('topic_core_idempotency_conflict','The original core operation already published another result')
            return {'record_id':identity_key,'status':status,'round_id':identity,'replayed':True}
        recovery = packet['review_packet']['artifact'].get('core_recovery')
        if operation in {'paper_selection','core_sources_draft','core_sources_review','core_draft','core_review'} and approved_set(conn,round_id=identity) and not recovery:
            raise FrameworkError('topic_core_frozen','An accepted portfolio cannot be replaced inside its round')
        conn.execute('INSERT INTO '+TABLE+' VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (identity_key,identity,operation,target,packet['packet_sha256'],canonical(packet),canonical(validated),job_id,call_id,status,now()))
        if operation == 'core_review' and status == 'accepted' and recovery:
            from .core_revision import activate
            activate(conn, draft, identity_key)
    return {'record_id':identity_key,'status':status,'round_id':identity,'core_set_id':identity_key if operation=='core_draft' else packet.get('core_set_id'),
            'scientific_acceptance':False,'next':projection(conn)}


def projection(conn, *, round_id=None, detail=False):
    identity = research_rounds.scope_id(conn) if round_id is None else round_id
    with research_rounds.historical_scope(conn, identity):
        return _projection(conn, identity, detail=detail)


def _projection(conn, identity, *, detail=False):
    from . import topic_core_materials as materials
    current = research_rounds.get(conn,identity)
    counts = dict(required=0,reviewed=0,sufficient=0,gap=0,pending=0,technical_wait=0,evidence_units=0)
    base = {'protocol':PROTOCOL if current else None,'round_id':identity,'core_set_id':None,'counts':counts,
            'paper_counts':{},'blocking_reasons':[],'usable_for_idea':False,'members':[],'operations':[]}
    from .search_obligations import current_policy, CANDIDATE_PROTOCOL
    if current_policy(conn) == CANDIDATE_PROTOCOL:
        core = approved_set(conn, round_id=identity) if current else None
        return {**base, 'protocol': CANDIDATE_PROTOCOL, 'stage': 'candidate_evidence',
                'status': 'advisory', 'core_set_id': core['record_id'] if core else None,
                'note': 'Historical Core review is retained; candidate dependencies own new evidence work.'}
    if not current or current.get('evidence_search_policy')!=PROTOCOL:
        return {**base,'status':'historical','stage':'historical','note':'No Topic-core portfolio was frozen under this historical protocol.'}
    if current.get('processing_policy')==research_rounds.FRESH_PROCESSING and not research_rounds.contract_binding(conn,identity):
        return {**base,'status':'startup_required','stage':'startup_required',
                'blocking_reasons':['research_round_startup_required'],'original_input_count':len(current.get('original_inputs',[]))}
    with research_rounds.historical_scope(conn,identity):
        searched = topic_search(conn)
    base['topic_search'] = searched
    selection = _latest(conn,'paper_selection',round_id=identity)
    if selection:
        base['paper_counts'] = {key:sum(x['verdict']==key for x in selection['result']['items']) for key in ('accepted','supporting','rejected','deferred')}
        base['paper_selection_id'] = selection['record_id']
    policy = source_policy(conn,identity)
    source_selection = approved_sources(conn,round_id=identity) if policy else None
    if policy:
        base['source_selection'] = materials.source_selection_projection(conn,identity,selection,policy,detail=detail)
    core = approved_set(conn,round_id=identity)
    if core is None:
        draft = _latest(conn,'core_draft',round_id=identity)
        review = _review_for(conn,draft) if draft else None
        stage = 'topic_search' if not searched['completed'] else 'paper_selection' if not selection else 'core_selection'
        blockers = ['topic_search_required'] if not searched['completed'] else ['topic_paper_selection_required'] if not selection else ['topic_core_set_required']
        pending = []
        if selection and policy and not source_selection:
            source_draft = _latest(conn,'core_sources_draft',round_id=identity)
            if source_draft and _material(source_draft).get('paper_selection',{}).get('packet_sha256')!=selection['packet_sha256']:
                source_draft = None
            source_review = _source_review_for(conn,source_draft) if source_draft else None
            stage = 'core_sources_selection' if not source_draft else 'core_sources_revision' if source_review else 'core_sources_review'
            blockers = ['topic_core_sources_review_required' if stage=='core_sources_review' else 'topic_core_sources_selection_required']
        elif selection:
            material = materials.selection_materials(conn,identity,selection['packet'],selection['result'],core_sources=source_selection)
            pending = material['pending_refs']
            if pending or not material['atoms']:
                stage='source_reading';blockers=['topic_source_reading_required']
            elif draft:
                current_material = action_packet(conn,'core_draft')['review_packet']['artifact']
                unchanged = all(current_material.get(k)==_material(draft).get(k) for k in ('atoms','sources','paper_selection','core_sources'))
                if not unchanged:
                    stage='core_selection';blockers=['topic_core_material_changed']
                elif not review:
                    stage='core_review';blockers=['topic_core_review_required']
                elif review['status']!='accepted':
                    stage='core_revision';blockers=['topic_core_revision_required']
        recovery = materials.source_recovery(conn,identity,source_selection) if source_selection else None
        if recovery:
            base['source_recovery'] = recovery
            source_draft = _latest(conn,'core_sources_draft',round_id=identity)
            pending_recovery = bool(source_draft and
                _material(source_draft).get('source_recovery',{}).get('previous_draft_id') == source_selection['record_id'])
            source_review = _source_review_for(conn,source_draft) if pending_recovery else None
            if pending_recovery and not source_review:
                stage='core_sources_review';blockers=['topic_core_sources_review_required']
            elif recovery['status']=='revision_available':
                stage='core_sources_revision';blockers=['source_access_revision_required']
            else:
                stage='source_reading';blockers=['source_recovery_'+recovery['status']]
        base.update(status='not_created' if not selection else 'selecting',stage=stage,blocking_reasons=blockers,pending_sources=pending)
        if searched['completed'] and not source_selection:
            base['operations'].append({'operation':'paper_selection','summary':'Screen every current Topic source candidate; preserve accepted/supporting/rejected/deferred reasons'})
        if stage in {'core_sources_selection','core_sources_revision'}:
            base['operations'].append({'operation':'core_sources_draft','summary':f"Select at most {policy['max_sources']} source papers by Topic coverage and redundancy; respect recorded access constraints and preserve all other candidates"})
        if stage=='core_sources_review':
            base['operations'].append({'operation':'core_sources_review','target_id':source_draft['record_id'],'summary':'Independently review the exact source selection before source processing'})
        from . import research_scope as scope_module
        if stage == 'source_reading' and scope_module.current(conn, round_id=identity) is not None:
            batch = materials.core_source_batch(conn, identity, source_selection) if source_selection else []
            if batch:
                base['core_source_batch'] = {'candidate_ids': [item['candidate_id'] for item in batch],
                                             'hit_ids': [item['hit_id'] for item in batch],
                                             'paper_ids': [item['paper_id'] for item in batch if item.get('paper_id')]}
                base['operations'].append({'operation':'process_core_sources',
                    'summary':'Process the independently reviewed core source papers in bounded parallel batches'})
        if stage in {'core_selection','core_revision'}:
            base['operations'].append({'operation':'core_draft','summary':'Propose the nonredundant Topic core set before any Idea'})
        if stage=='core_review':
            base['operations'].append({'operation':'core_review','target_id':draft['record_id'],'summary':'Independently review the exact core portfolio and source semantics'})
        # An unchanged packet consumes its original scientific decision. New
        # queries, reading or a concrete revision can expose a different packet.
        available = []
        for task in base['operations']:
            if task['operation'] == 'process_core_sources':
                available.append(task)
                continue
            try:
                packet = action_packet(conn,task['operation'],task.get('target_id'))
                if not saved_output(conn,task['operation'],packet):
                    available.append(task)
            except FrameworkError:
                continue
        base['operations'] = available
        if detail:
            base.update(paper_selection=selection,proposal=draft,review=review)
        return base
    base['core_set_id']=core['record_id']
    members=_members(core);counts['required']=len(members)
    from . import research_scope
    focused = research_scope.current(conn) is not None
    for item in members:
        assessment=_latest(conn,'core_exploration',round_id=identity,target_id=item['atom_id'])
        from .core_revision import reusable
        reused = reusable(conn, core['record_id'], assessment)
        valid=bool(assessment and (assessment['packet'].get('core_set_id')==core['record_id'] or reused))
        state=assessment['status'] if valid else 'unreviewed'
        budget = research_scope.core_usage(conn,item['atom_id'],round_id=identity) if focused else None
        limits=[];blocking=[];trace={};current_packet=None
        try:
            target=_target(conn,core,item['atom_id'])
            trace=materials.exploration_materials(conn,identity,target)
            if trace.get('pending') or trace.get('unknown') or trace.get('technical_failures'):
                state='technical_wait'
            elif valid:
                from .topic_core_contracts import build_packet
                material=_material(core)
                current_packet=build_packet(kind='core_exploration',topic=_topic(conn),round_id=identity,
                    atoms=material['atoms'],sources=material['sources'],
                    core_set={'core_set_id':core['record_id'],'draft':core['result']},target=target,exploration=trace,
                    core_portfolio=_core_portfolio(conn))
                if current_packet['packet_sha256']!=assessment['packet_sha256'] and not reusable(conn, core['record_id'], assessment, packet=current_packet):
                    state='unreviewed';valid=False;blocking=['core_exploration_changed']
            limits=trace.get('limitations',[])
        except FrameworkError as error:
            state='technical_wait';blocking=[error.code]
        if state in {'sufficient','gap'}:
            counts['reviewed']+=1;counts[state]+=1
        elif state=='technical_wait':counts['technical_wait']+=1
        else:counts['pending']+=1
        member={'atom_id':item['atom_id'],'role':'core','reason':item['reason'],'rq_ids':item['rq_ids'],
            'state':state,'limitations':list({canonical(v):v for v in [*item.get('limitations',[]),*limits]}.values()),
            'assessment_id':assessment['record_id'] if assessment else None,'blocking_reasons':blocking,
            **({'evidence_budget':budget} if budget is not None else {})}
        if valid:
            context = _assessment_context(conn, assessment)
            member['assessment']={k:context[k] for k in ('verdict','reason','developments','applicability','limitations','gap','next_searches',
                'relation_coverage','coverage_diagnostics','evidence_qualification',
                'explanatory_annotations','explanation_operation_id','explanation_processing_id') if k in context}
        base['members'].append(member)
        if (state not in {'sufficient','gap','technical_wait'} and trace.get('queries')
                and (not focused or research_scope.evaluation_allowed(conn,item['atom_id'],round_id=identity))
                and not (valid and assessment)):
            base['operations'].append({'operation':'core_exploration','target_id':item['atom_id'],
                'identity':item['atom_id'],
                'summary':'Independently assess source/development/boundary exploration for this frozen core'})
    # Count only actual supplementary source units, never upgrade them to core.
    if has_table(conn,'evidence'):
        candidates=rows(conn,"SELECT e.evidence_id,e.paper_id FROM evidence e JOIN jobs j ON j.job_id=e.job_id WHERE e.kind='atom' AND e.status='admitted' AND json_type(j.payload,'$.evidence_target')='object'")
        core_ids={m['atom_id'] for m in members}
        counts['evidence_units']=sum(x['evidence_id'] not in core_ids and research_rounds.allows_paper(conn,x['paper_id'],round_id=identity) for x in candidates)
    ready=bool(members) and counts['reviewed']==counts['required']
    base.update(status='ready' if ready else 'technical_wait' if counts['technical_wait'] else 'exploring',
                stage='ready' if ready else 'core_exploration',usable_for_idea=ready,
                blocking_reasons=[] if ready else ['topic_core_exploration_required'])
    if not ready:
        from .core_revision import context, pending
        recovery, proposal = context(conn, core), pending(conn, core)
        if recovery:
            base['core_recovery'] = recovery
            reviewed = _review_for(conn, proposal) if proposal else None
            if proposal and not reviewed:
                base['operations'].append({'operation': 'core_review', 'target_id': proposal['record_id'],
                    'summary': 'Independently review the replacement portfolio, retained coverage and disclosed gaps'})
                base.update(status='revising_core', stage='core_review')
            elif recovery['remaining_proposals'] > 0:
                base['operations'].append({'operation': 'core_draft',
                    'summary': 'Propose an alternative or reduced CoreSet for exhausted paths; disclose gaps and preserve the original questions'})
                base.update(status='revising_core', stage='core_revision')
            else:
                base['blocking_reasons'].append('core_revision_exhausted')
    if detail:base.update(core_set=core,paper_selection=selection,reviews=records(conn,round_id=identity,kind='core_exploration'))
    return base


def require_ready(conn, *, round_id=None):
    value=projection(conn,round_id=round_id)
    if not value['usable_for_idea']:
        raise FrameworkError('topic_core_not_ready','Independently assess every frozen Topic core before scientific authoring; a ready citation subset is insufficient')
    return value


def version_binding(conn):
    from .search_obligations import current_policy, CANDIDATE_PROTOCOL
    if current_policy(conn) not in {PROTOCOL, CANDIDATE_PROTOCOL}:return {}
    from ..execution.context import current_context
    context=current_context(conn);identity=research_rounds.active_id(conn)
    if not context or research_rounds.execution_round(conn,context['execution_id'])!=identity:
        raise FrameworkError('research_round_inactive','A scientific version requires its active round execution')
    if current_policy(conn) == CANDIDATE_PROTOCOL:
        return {'round_id': identity, 'evidence_search_policy': CANDIDATE_PROTOCOL}
    value=require_ready(conn,round_id=identity)
    return {'round_id':identity,'core_set_id':value['core_set_id'],'evidence_search_policy':PROTOCOL,
            'core_assessment_ids':{m['atom_id']:m['assessment_id'] for m in value['members']}}


def author_context(conn, version=None):
    if version is None:
        value=require_ready(conn)
        return {k:value[k] for k in ('protocol','round_id','core_set_id','counts','members')}
    provenance=version.get('provenance',{})
    if provenance.get('evidence_search_policy')!=PROTOCOL:
        return None
    rid=provenance.get('round_id');core_id=provenance.get('core_set_id')
    core=approved_set(conn,round_id=rid,core_set_id=core_id)
    if not core or core['record_id']!=core_id:
        raise FrameworkError('topic_core_binding_invalid','The scientific version must retain its exact reviewed core set')
    bindings=provenance.get('core_assessment_ids') or {}
    if set(bindings)!={m['atom_id'] for m in _members(core)}:
        raise FrameworkError('topic_core_binding_invalid','Every original core assessment must remain bound')
    result=[]
    for item in _members(core):
        matches=[r for r in records(conn,round_id=rid,kind='core_exploration',target_id=item['atom_id']) if r['record_id']==bindings[item['atom_id']]]
        from .core_revision import reusable
        if len(matches)!=1 or matches[0]['status'] not in {'sufficient','gap'} or (matches[0]['packet'].get('core_set_id')!=core_id and not reusable(conn,core_id,matches[0])):
            raise FrameworkError('topic_core_binding_invalid','The version cannot substitute a later or unrelated exploration assessment')
        result.append({**item,'assessment_id':matches[0]['record_id'],'state':matches[0]['status'],
                       'assessment':_assessment_context(conn, matches[0])})
    return {'protocol':PROTOCOL,'round_id':rid,'core_set_id':core_id,'members':result,
            'counts':{'required':len(result),'reviewed':len(result)}}


def require_exploration_target(conn, atom_id, *, job_id):
    """Enforce the same pre-Idea scope at the actual X92 write boundary."""
    from .search_obligations import current_policy
    if current_policy(conn) != PROTOCOL:
        return
    core = approved_set(conn)
    if core is None:
        raise FrameworkError('topic_core_set_required', 'Freeze the independently reviewed Topic core set before atom supplementation')
    if atom_id not in {item['atom_id'] for item in _members(core)} and not projection(conn)['usable_for_idea']:
        raise FrameworkError('topic_core_member_required', 'Complete all frozen core exploration before adding other technical dependencies')
    from ..execution.context import require_job
    owned = require_job(conn,job_id,publish=True)
    if research_rounds.execution_round(conn,owned['execution_id']) != research_rounds.active_id(conn):
        raise FrameworkError('research_round_inactive','Atom supplementation belongs to the active round execution')
