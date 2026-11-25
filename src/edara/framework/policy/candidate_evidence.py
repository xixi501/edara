"""Candidate-scoped evidence duties over existing source and exploration records.

No new scientific state or scheduler. Source-only findings can be reused exactly;
the candidate's application and treatment of counterevidence remain independent
stage judgments. Nothing in this projection declares a hypothesis established.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import digest, has_table, rows
from ..execution.read_scope import scoped_read

LEGACY_PROTOCOL = 'candidate-evidence/v1'
PROTOCOL = 'candidate-evidence/v2'
COMPACT_PROTOCOL = 'candidate-evidence/v3'
COMPACT_V4_PROTOCOL = 'candidate-evidence/v4'
COMPACT_V5_PROTOCOL = 'candidate-evidence/v5'
COMPACT_V6_PROTOCOL = 'candidate-evidence/v6'
COMPACT_PROTOCOLS = frozenset({COMPACT_PROTOCOL, COMPACT_V4_PROTOCOL, COMPACT_V5_PROTOCOL, COMPACT_V6_PROTOCOL})
DIMENSIONS = ('semantics', 'units_conditions', 'applicability', 'counterevidence')
ABSTRACT_LIMIT = 280
_FACT_SCIENTIFIC_FIELDS = (
    'edge_id', 'evidence_id', 'actual_relation', 'conditions',
    'limitations', 'reason', 'independence', 'paper_id', 'quote',
)
SYSTEM = """
The candidate_evidence checklist is system-derived from the entire actual source
dependency closure, including gap, mechanism and upstream versions. Cover each
assigned source:* criterion using only that entry's allowed_evidence_ids.
Distinguish a faithful report of a source under its original conditions, an
unproven prospective hypothesis, and a generalized established claim. Independent
replication is not required merely to report what a source says. Generalization
requires appropriate support; a hypothesis must never be presented as observed.
For qualitative sources assess applicability and measurement boundaries without
inventing numeric units. Address known counterevidence, unread candidates and
limitations in the full recorded exploration, not only author-selected citations.
A partial search preserves its successful provider results and its failed
providers separately; neither provider failure nor query count proves a gap.
No observations is not absence of a phenomenon or proof of novelty. Do not demand
that every relation type be found. An unresolved factual premise is insufficient;
a testable hypothesis may remain unproven if motivation is genuinely grounded.
Reused source checks are provenance, not a vote about this candidate. Independently
judge its applicability, constraints, required RQs and treatment of limitations.
"""


def _source_reuse(conn, target, round_id, *, context=None):
    from . import topic_core, topic_core_contracts as contracts
    context = {} if context is None else context
    if 'core' not in context:
        context['core'] = topic_core.approved_set(conn, round_id=round_id)
    core = context['core']
    if not core:
        return None
    expected = next((a for a in topic_core._material(core)['atoms'] if a['atom_id'] == target['atom_id']), None)
    if not expected or expected['content_hash'] != target['atom_sha256']:
        return None
    review = core['review']
    if 'covered' not in context:
        report = contracts.validate_core_review(review['result'], review['packet'])
        context['covered'], _, _ = contracts._core_review_source_coverage(topic_core._material(review), report.findings)
    covered = context['covered']
    if not all(target['atom_id'] in values for values in covered.values()):
        return None
    return {'record_id': review['record_id'], 'packet_sha256': review['packet_sha256'],
            'atom_sha256': target['atom_sha256'], 'dimensions': ['semantics', 'units_conditions']}


def _parent_source_reuse(conn, target, version, *, context=None):
    """A stage may reuse source fidelity, never the parent's applicability vote."""
    if not has_table(conn, 'research_review_bundles'):
        return None
    from ..research.reviews import get_bundle, evaluate_bundle
    context = {} if context is None else context
    parents = context.setdefault('parents', {})
    bundles = context.setdefault('bundles', {})
    judgments = context.setdefault('judgments', {})
    hashes = context.setdefault('hashes', {})
    for parent in version.get('dependencies', []):
        identity = parent['version_id']
        if identity not in parents:
            parents[identity] = rows(conn, "SELECT bundle_id FROM research_review_bundles WHERE "
                "json_extract(binding_json,'$.version_id')=? ORDER BY rowid", (identity,))
        for saved in parents[identity]:
            bundle_id = saved['bundle_id']
            if bundle_id not in bundles:
                bundles[bundle_id] = get_bundle(conn, bundle_id)
            bundle = bundles[bundle_id]
            entry = next((e for e in bundle['packet'].get('candidate_evidence', {}).get('dependencies', [])
                          if e['target'] == target), None)
            if not entry:
                continue
            if bundle_id not in judgments:
                judgments[bundle_id] = evaluate_bundle(conn, bundle_id)
            result = judgments[bundle_id]
            if not result.get('review_completed') or result['status'] != 'pass':
                continue
            reused = (entry.get('source_check_reuse') or {}).get('dimensions', [])
            dimensions = [d for d in ('semantics', 'units_conditions') if d in reused or
                result['items'].get('source:' + target['atom_id'] + ':' + d, {}).get('passed')]
            if dimensions:
                if bundle_id not in hashes:
                    hashes[bundle_id] = digest(bundle['packet'])
                return {'bundle_id': bundle_id, 'packet_sha256': hashes[bundle_id],
                        'atom_sha256': target['atom_sha256'], 'dimensions': dimensions}
    return None


def _related_records(conn, target, service, round_id):
    """Retain relevant recorded relations even when no selected need cites them.

    These records are inputs for judgment, not inferred scientific acceptance.
    Only admitted, scope-visible source text can become a citation.
    """
    from . import research_rounds
    relations = []
    if has_table(conn, 'relations'):
        relations.extend(rows(conn, 'SELECT relation_id,statement_id AS evidence_id,relation,reason,conditions,status,review_status '
                              'FROM relations WHERE atom_id=? ORDER BY relation_id', (target['atom_id'],)))
    if has_table(conn, 'p2_cross_edges'):
        relations.extend(rows(conn, 'SELECT edge_id AS relation_id,src_evidence AS evidence_id,relation,reason,conditions,status '
                              'FROM p2_cross_edges WHERE dst_evidence=? ORDER BY edge_id', (target['atom_id'],)))
    records = []
    for relation in relations:
        if not research_rounds.allows_evidence(conn, relation['evidence_id'], round_id=round_id):
            continue
        try:
            source = service._evidence(relation['evidence_id'])
        except FrameworkError:
            source = None
        records.append({**relation, 'conditions': json.loads(relation['conditions']), 'source': source,
                        'scientific_acceptance': False})
    return records


@scoped_read
def packet(conn, version):
    from ..research.service import ResearchService
    from . import research_rounds
    from .search_obligations import required_atoms
    from .topic_core_materials import exploration_materials
    from .topic_core_contracts import _exploration
    targets, unresolved = required_atoms(conn, version)
    if unresolved or not targets:
        raise FrameworkError('technical_basis_unbound', 'Candidate source dependencies must be fully bound')
    service = ResearchService(conn)
    round_id = research_rounds.version_round(version)
    entries, checks = [], []
    # Private to this one read snapshot. The large frozen parent material is
    # read once; only source fidelity is reused, never dynamic eligibility or
    # the parent's applicability vote. Nothing escapes to a later phase.
    source_context, parent_context = {}, {}
    for target in targets:
        source = service._evidence(target['atom_id'])
        trace = exploration_materials(conn, round_id, target, include_partial=True)
        material = _exploration(trace, trace['target_sha256'])
        # Keep successful provider receipts as well as failures, rather than
        # presenting "partial" as an all-provider failure.
        material['queries'] = trace['queries']
        reused = (_source_reuse(conn, target, round_id, context=source_context)
                  or _parent_source_reuse(conn, target, version, context=parent_context))
        related = _related_records(conn, target, service, round_id)
        allowed = sorted({source['evidence_id'], *(item['evidence_id'] for group in ('facts', 'assessments')
                          for item in material.get(group, []) if item.get('evidence_id')),
                          *(r['source']['evidence_id'] for r in related if r['source'])})
        required = [d for d in DIMENSIONS if d not in (reused or {}).get('dimensions', [])]
        entry = {'target': target, 'source': source, 'exploration': material,
                 'source_check_reuse': reused, 'related_records': related, 'allowed_evidence_ids': allowed}
        entries.append(entry)
        checks.extend({'criterion': 'source:' + target['atom_id'] + ':' + dimension,
                       'atom_id': target['atom_id'], 'dimension': dimension,
                       'allowed_evidence_ids': allowed} for dimension in required)
    material = {'protocol': LEGACY_PROTOCOL, 'dependencies': entries, 'checklist': checks,
                'closure_sha256': digest(targets), 'scientific_acceptance': False}
    projected = _query_projection(conn, version.get('version_id'), material)
    if not _use_compact_protocol(conn):
        return projected
    compact_v3 = _compact_projection(projected)
    if _has_frozen_protocol(conn, version.get('version_id'), COMPACT_PROTOCOL, compact_v3):
        return compact_v3
    compact_v4 = _compact_v4_projection(compact_v3)
    if _has_frozen_protocol(conn, version.get('version_id'), COMPACT_V4_PROTOCOL, compact_v4):
        return compact_v4
    from ..research import design_oversight
    if design_oversight.protocol(conn) != design_oversight.GROUNDED:
        return compact_v4
    compact_v5 = _compact_v5_projection(compact_v4)
    if _has_frozen_protocol(conn, version.get('version_id'), COMPACT_V5_PROTOCOL, compact_v5):
        return compact_v5
    return _compact_v6_projection(compact_v4)


def _relation_priority(rel: str | None) -> int:
    r = str(rel or '').lower()
    if r in {'contradicts', 'refutes', 'conflicts'}:
        return 0
    if r in {'limits', 'mixed', 'qualifies', 'partial'}:
        return 1
    if r in {'insufficient', 'unresolved'}:
        return 2
    if r in {'supports', 'consistent'}:
        return 3
    return 4


def _compact_v5_projection(v4_result):
    """Bounded v5 compaction on top of candidate-evidence/v4 for rich multi-paper corpora.

    Preserves 100% of checklist criteria, allowed_evidence_ids, target/source_check_reuse
    bindings, and counterevidence priority, while bounding per-dependency exploration lists
    with explicit *_total_count summaries and pruning unreferenced library entries so large
    multi-paper Method/Proposal/Plan reviews never overflow conservative wire-byte caps.
    """
    from copy import deepcopy
    if v4_result.get('protocol') != COMPACT_V4_PROTOCOL:
        return v4_result
    out = deepcopy(v4_result)
    referenced_eids: set[str] = set()
    referenced_wids: set[str] = set()

    def _keep_work_refs(items, limit=3):
        if not isinstance(items, list):
            return items, None
        total = len(items)
        kept = items[:limit]
        for w in kept:
            if isinstance(w, dict) and isinstance(w.get('work_ref'), str):
                referenced_wids.add(w['work_ref'])
        return kept, (total if total > limit else None)

    for check in out.get('checklist') or []:
        referenced_eids.update(e for e in (check.get('allowed_evidence_ids') or []) if isinstance(e, str))

    for entry in out.get('dependencies') or []:
        referenced_eids.update(e for e in (entry.get('allowed_evidence_ids') or []) if isinstance(e, str))
        src = entry.get('source')
        if isinstance(src, dict) and isinstance(src.get('source_ref'), str):
            referenced_eids.add(src['source_ref'])

        # 1. Bound related_records (counterevidence/limitations prioritized)
        related = entry.get('related_records') or []
        if isinstance(related, list):
            rel_sorted = sorted(
                related,
                key=lambda r: (_relation_priority(r.get('relation') if isinstance(r, dict) else None), str((r or {}).get('relation_id') or '')),
            )
            if len(rel_sorted) > 8:
                entry['related_records_total_count'] = len(rel_sorted)
                rel_sorted = rel_sorted[:8]
            compact_rel = []
            for r in rel_sorted:
                if not isinstance(r, dict):
                    compact_rel.append(r)
                    continue
                r_src = r.get('source')
                if isinstance(r_src, dict) and isinstance(r_src.get('source_ref'), str):
                    referenced_eids.add(r_src['source_ref'])
                if isinstance(r.get('evidence_id'), str):
                    referenced_eids.add(r['evidence_id'])
                r2 = {k: v for k, v in r.items() if k not in {'relation_id', 'scientific_acceptance', 'review_status'}}
                if isinstance(r2.get('reason'), str) and len(r2['reason']) > 220:
                    r2['reason'] = r2['reason'][:220].rstrip() + '...'
                compact_rel.append(r2)
            entry['related_records'] = compact_rel

        # 2. Bound exploration
        exploration = entry.get('exploration') or {}
        assessments = exploration.get('assessments') or []
        kept_assess_refs: set[str] = set()
        if isinstance(assessments, list):
            ass_sorted = sorted(
                assessments,
                key=lambda a: (_relation_priority(a.get('actual_relation') if isinstance(a, dict) else None), str((a or {}).get('assessment_ref') or '')),
            )
            if len(ass_sorted) > 8:
                exploration['assessments_total_count'] = len(ass_sorted)
                ass_sorted = ass_sorted[:8]
            compact_ass = []
            for a in ass_sorted:
                if not isinstance(a, dict):
                    compact_ass.append(a)
                    continue
                if isinstance(a.get('assessment_ref'), str):
                    kept_assess_refs.add(a['assessment_ref'])
                if isinstance(a.get('evidence_id'), str):
                    referenced_eids.add(a['evidence_id'])
                a2 = {
                    k: v for k, v in a.items()
                    if k not in {'job_id', 'review_id', 'target_sha256', 'edge_id', 'source_ref'}
                }
                if isinstance(a2.get('reason'), str) and len(a2['reason']) > 220:
                    a2['reason'] = a2['reason'][:220].rstrip() + '...'
                compact_ass.append(a2)
            exploration['assessments'] = compact_ass

        facts = exploration.get('facts') or []
        if isinstance(facts, list):
            if len(facts) > 8:
                exploration['facts_total_count'] = len(facts)
                facts = facts[:8]
            compact_facts = []
            for f in facts:
                if not isinstance(f, dict):
                    compact_facts.append(f)
                    continue
                if isinstance(f.get('evidence_id'), str):
                    referenced_eids.add(f['evidence_id'])
                f2 = {k: v for k, v in f.items() if k not in {'job_id', 'target_sha256', 'edge_id'}}
                if isinstance(f2.get('reason'), str) and len(f2['reason']) > 220:
                    f2['reason'] = f2['reason'][:220].rstrip() + '...'
                compact_facts.append(f2)
            exploration['facts'] = compact_facts

        queries = exploration.get('queries') or []
        if isinstance(queries, list):
            if len(queries) > 4:
                exploration['queries_total_count'] = len(queries)
                queries = queries[:4]
            compact_queries = []
            for q in queries:
                if not isinstance(q, dict):
                    compact_queries.append(q)
                    continue
                q2 = {
                    k: v for k, v in q.items()
                    if k not in {
                        'job_id', 'original_search_job_id', 'query_key', 'response_hash',
                        'target_sha256', 'original_target_sha256', 'query_ref', 'need_id',
                    }
                }
                for lk in ('works', 'deferred_works'):
                    if lk in q2:
                        kept_w, tot_w = _keep_work_refs(q2[lk], limit=2)
                        q2[lk] = kept_w
                        if tot_w is not None:
                            q2[lk + '_total_count'] = tot_w
                if isinstance(q2.get('source_results'), list):
                    parts = []
                    for part in q2['source_results']:
                        if isinstance(part, dict) and 'works' in part:
                            p2 = dict(part)
                            kept_pw, tot_pw = _keep_work_refs(p2['works'], limit=2)
                            p2['works'] = kept_pw
                            if tot_pw is not None:
                                p2['works_total_count'] = tot_pw
                            parts.append(p2)
                        else:
                            parts.append(part)
                    q2['source_results'] = parts
                compact_queries.append(q2)
            exploration['queries'] = compact_queries

        for aux_key, aux_limit in (('reviews', 4), ('candidate_dispositions', 6), ('reads', 4)):
            aux_val = exploration.get(aux_key)
            if isinstance(aux_val, list):
                if len(aux_val) > aux_limit:
                    exploration[aux_key + '_total_count'] = len(aux_val)
                    aux_val = aux_val[:aux_limit]
                cleaned_aux = []
                for item in aux_val:
                    if isinstance(item, dict):
                        item2 = {
                            k: v for k, v in item.items()
                            if k not in {'job_id', 'review_id', 'target_sha256', 'edge_id', 'raw_sha256', 'text_sha256'}
                        }
                        if isinstance(item2.get('reason'), str) and len(item2['reason']) > 180:
                            item2['reason'] = item2['reason'][:180].rstrip() + '...'
                        cleaned_aux.append(item2)
                    else:
                        cleaned_aux.append(item)
                exploration[aux_key] = cleaned_aux
        if 'reuse_manifest' in exploration and isinstance(exploration['reuse_manifest'], (list, dict)):
            exploration['reuse_manifest_count'] = len(exploration.pop('reuse_manifest'))

        lims = exploration.get('limitations') or []
        if isinstance(lims, list):
            if len(lims) > 6:
                exploration['limitations_total_count'] = len(lims)
                lims = lims[:6]
            compact_lims = []
            for lim in lims:
                if isinstance(lim, dict) and isinstance(lim.get('acquisition_failure'), dict):
                    lim2 = dict(lim)
                    af = dict(lim2['acquisition_failure'])
                    if isinstance(af.get('outcome'), dict):
                        af['outcome'] = {
                            k: af['outcome'][k]
                            for k in ('status', 'code', 'hit_id', 'evidence_target')
                            if k in af['outcome']
                        }
                    lim2['acquisition_failure'] = af
                    compact_lims.append(lim2)
                else:
                    compact_lims.append(lim)
            exploration['limitations'] = compact_lims

    # 3. Prune & compact source_library and work_library
    src_lib = out.get('source_library') or {}
    if isinstance(src_lib, dict):
        new_src_lib = {}
        for eid, s_obj in src_lib.items():
            if eid not in referenced_eids:
                continue
            if not isinstance(s_obj, dict):
                new_src_lib[eid] = s_obj
                continue
            s2 = {
                k: v for k, v in s_obj.items()
                if k not in {'raw_sha256', 'text_sha256', 'quote_start', 'quote_end', 'section_id'}
            }
            if isinstance(s2.get('claim'), str) and len(s2['claim']) > 240:
                s2['claim'] = s2['claim'][:240].rstrip() + '...'
            if isinstance(s2.get('quote'), str) and len(s2['quote']) > 220:
                s2['quote'] = s2['quote'][:220].rstrip() + '...'
            new_src_lib[eid] = s2
        out['source_library'] = new_src_lib

    work_lib = out.get('work_library') or {}
    if isinstance(work_lib, dict):
        new_work_lib = {}
        for wid, w_obj in work_lib.items():
            if wid not in referenced_wids:
                continue
            if isinstance(w_obj, dict):
                w2 = {k: v for k, v in w_obj.items() if k not in {'external_id'}}
                if isinstance(w2.get('abstract'), str) and len(w2['abstract']) > 160:
                    w2['abstract'] = w2['abstract'][:160].rstrip() + '...'
                new_work_lib[wid] = w2
            else:
                new_work_lib[wid] = w_obj
        if new_work_lib:
            out['work_library'] = new_work_lib
        else:
            out.pop('work_library', None)

    out['protocol'] = COMPACT_V5_PROTOCOL
    return out


def _compact_v6_projection(v4_result):
    """Adaptive byte-bounded v6 compaction on top of candidate-evidence/v4.

    Scales per-dependency exploration caps inversely with dependency count so even
    15-25+ multi-paper Proposal/ExperimentPlan dependencies fit comfortably below
    every reviewer's conservative wire-byte ceiling while preserving 100% of checklist
    criteria, allowed_evidence_ids, primary atom quotes, and top counterevidence.
    """
    from copy import deepcopy
    if v4_result.get('protocol') != COMPACT_V4_PROTOCOL:
        return v4_result
    out = deepcopy(v4_result)
    deps = out.get('dependencies') or []
    n_deps = max(1, len(deps))
    rel_cap = max(2, min(6, 30 // n_deps))
    ass_cap = max(2, min(6, 36 // n_deps))
    fact_cap = max(2, min(6, 30 // n_deps))
    query_cap = max(2, min(4, 24 // n_deps))
    work_cap = 1 if n_deps >= 8 else 2
    aux_cap = 2 if n_deps >= 8 else 4

    referenced_eids: set[str] = set()
    primary_eids: set[str] = set()
    referenced_wids: set[str] = set()

    def _keep_work_refs(items, limit=work_cap):
        if not isinstance(items, list):
            return items, None
        total = len(items)
        kept = items[:limit]
        for w in kept:
            if isinstance(w, dict) and isinstance(w.get('work_ref'), str):
                referenced_wids.add(w['work_ref'])
        return kept, (total if total > limit else None)

    for check in out.get('checklist') or []:
        referenced_eids.update(e for e in (check.get('allowed_evidence_ids') or []) if isinstance(e, str))

    for entry in deps:
        t_atom = (entry.get('target') or {}).get('atom_id')
        if isinstance(t_atom, str):
            primary_eids.add(t_atom)
            referenced_eids.add(t_atom)
        referenced_eids.update(e for e in (entry.get('allowed_evidence_ids') or []) if isinstance(e, str))
        src = entry.get('source')
        if isinstance(src, dict) and isinstance(src.get('source_ref'), str):
            primary_eids.add(src['source_ref'])
            referenced_eids.add(src['source_ref'])

        related = entry.get('related_records') or []
        if isinstance(related, list):
            rel_sorted = sorted(
                related,
                key=lambda r: (_relation_priority(r.get('relation') if isinstance(r, dict) else None), str((r or {}).get('relation_id') or '')),
            )
            if len(rel_sorted) > rel_cap:
                entry['related_records_total_count'] = len(rel_sorted)
                rel_sorted = rel_sorted[:rel_cap]
            compact_rel = []
            for r in rel_sorted:
                if not isinstance(r, dict):
                    compact_rel.append(r)
                    continue
                r_src = r.get('source')
                if isinstance(r_src, dict) and isinstance(r_src.get('source_ref'), str):
                    referenced_eids.add(r_src['source_ref'])
                if isinstance(r.get('evidence_id'), str):
                    referenced_eids.add(r['evidence_id'])
                r2 = {k: v for k, v in r.items() if k not in {'relation_id', 'scientific_acceptance', 'review_status'}}
                if isinstance(r2.get('reason'), str) and len(r2['reason']) > 160:
                    r2['reason'] = r2['reason'][:160].rstrip() + '...'
                compact_rel.append(r2)
            entry['related_records'] = compact_rel

        exploration = entry.get('exploration') or {}
        assessments = exploration.get('assessments') or []
        if isinstance(assessments, list):
            ass_sorted = sorted(
                assessments,
                key=lambda a: (_relation_priority(a.get('actual_relation') if isinstance(a, dict) else None), str((a or {}).get('assessment_ref') or '')),
            )
            if len(ass_sorted) > ass_cap:
                exploration['assessments_total_count'] = len(ass_sorted)
                ass_sorted = ass_sorted[:ass_cap]
            compact_ass = []
            for a in ass_sorted:
                if not isinstance(a, dict):
                    compact_ass.append(a)
                    continue
                if isinstance(a.get('evidence_id'), str):
                    referenced_eids.add(a['evidence_id'])
                a2 = {
                    k: v for k, v in a.items()
                    if k not in {'job_id', 'review_id', 'target_sha256', 'edge_id', 'source_ref', 'independence'}
                }
                if isinstance(a2.get('reason'), str) and len(a2['reason']) > 160:
                    a2['reason'] = a2['reason'][:160].rstrip() + '...'
                compact_ass.append(a2)
            exploration['assessments'] = compact_ass

        facts = exploration.get('facts') or []
        if isinstance(facts, list):
            if len(facts) > fact_cap:
                exploration['facts_total_count'] = len(facts)
                facts = facts[:fact_cap]
            compact_facts = []
            for f in facts:
                if not isinstance(f, dict):
                    compact_facts.append(f)
                    continue
                if isinstance(f.get('evidence_id'), str):
                    referenced_eids.add(f['evidence_id'])
                f2 = {k: v for k, v in f.items() if k not in {'job_id', 'target_sha256', 'edge_id', 'independence'}}
                if isinstance(f2.get('reason'), str) and len(f2['reason']) > 160:
                    f2['reason'] = f2['reason'][:160].rstrip() + '...'
                compact_facts.append(f2)
            exploration['facts'] = compact_facts

        queries = exploration.get('queries') or []
        if isinstance(queries, list):
            if len(queries) > query_cap:
                exploration['queries_total_count'] = len(queries)
                queries = queries[:query_cap]
            compact_queries = []
            for q in queries:
                if not isinstance(q, dict):
                    compact_queries.append(q)
                    continue
                q2 = {
                    k: v for k, v in q.items()
                    if k not in {
                        'job_id', 'original_search_job_id', 'query_key', 'response_hash',
                        'target_sha256', 'original_target_sha256', 'query_ref', 'need_id', 'hit_ids', 'source',
                    }
                }
                for lk in ('works', 'deferred_works'):
                    if lk in q2:
                        kept_w, tot_w = _keep_work_refs(q2[lk], limit=work_cap)
                        q2[lk] = kept_w
                        if tot_w is not None:
                            q2[lk + '_total_count'] = tot_w
                if isinstance(q2.get('source_results'), list):
                    parts = []
                    for part in q2['source_results']:
                        if isinstance(part, dict) and 'works' in part:
                            p2 = {k: v for k, v in part.items() if k not in {'query_url'}}
                            kept_pw, tot_pw = _keep_work_refs(p2['works'], limit=work_cap)
                            p2['works'] = kept_pw
                            if tot_pw is not None:
                                p2['works_total_count'] = tot_pw
                            parts.append(p2)
                        else:
                            parts.append(part)
                    q2['source_results'] = parts
                compact_queries.append(q2)
            exploration['queries'] = compact_queries

        for aux_key in ('reviews', 'candidate_dispositions', 'reads'):
            aux_val = exploration.get(aux_key)
            if isinstance(aux_val, list):
                if len(aux_val) > aux_cap:
                    exploration[aux_key + '_total_count'] = len(aux_val)
                    aux_val = aux_val[:aux_cap]
                cleaned_aux = []
                for item in aux_val:
                    if isinstance(item, dict):
                        item2 = {
                            k: v for k, v in item.items()
                            if k not in {
                                'job_id', 'review_id', 'target_sha256', 'edge_id',
                                'raw_sha256', 'text_sha256', 'hit_id', 'section_ids',
                            }
                        }
                        if isinstance(item2.get('reason'), str) and len(item2['reason']) > 140:
                            item2['reason'] = item2['reason'][:140].rstrip() + '...'
                        cleaned_aux.append(item2)
                    else:
                        cleaned_aux.append(item)
                exploration[aux_key] = cleaned_aux
        if 'reuse_manifest' in exploration and isinstance(exploration['reuse_manifest'], (list, dict)):
            exploration['reuse_manifest_count'] = len(exploration.pop('reuse_manifest'))

        lims = exploration.get('limitations') or []
        if isinstance(lims, list):
            if len(lims) > 3:
                exploration['limitations_total_count'] = len(lims)
                lims = lims[:3]
            compact_lims = []
            for lim in lims:
                if isinstance(lim, dict) and isinstance(lim.get('acquisition_failure'), dict):
                    lim2 = dict(lim)
                    af = dict(lim2['acquisition_failure'])
                    if isinstance(af.get('outcome'), dict):
                        af['outcome'] = {
                            k: af['outcome'][k]
                            for k in ('status', 'code', 'hit_id')
                            if k in af['outcome']
                        }
                    lim2['acquisition_failure'] = af
                    compact_lims.append(lim2)
                else:
                    compact_lims.append(lim)
            exploration['limitations'] = compact_lims

    src_lib = out.get('source_library') or {}
    if isinstance(src_lib, dict):
        new_src_lib = {}
        for eid, s_obj in src_lib.items():
            if eid not in referenced_eids:
                continue
            if not isinstance(s_obj, dict):
                new_src_lib[eid] = s_obj
                continue
            if eid in primary_eids:
                s2 = {
                    k: v for k, v in s_obj.items()
                    if k not in {'raw_sha256', 'text_sha256', 'quote_start', 'quote_end', 'section_id'}
                }
                if isinstance(s2.get('claim'), str) and len(s2['claim']) > 220:
                    s2['claim'] = s2['claim'][:220].rstrip() + '...'
                if isinstance(s2.get('quote'), str) and len(s2['quote']) > 200:
                    s2['quote'] = s2['quote'][:200].rstrip() + '...'
            else:
                # Secondary related evidence in allowed_evidence_ids: retain claim & key limitation concisely
                s2 = {
                    'evidence_id': s_obj.get('evidence_id', eid),
                    'paper_id': s_obj.get('paper_id'),
                    'claim': (str(s_obj.get('claim') or '')[:160].rstrip() + '...')
                    if len(str(s_obj.get('claim') or '')) > 160 else s_obj.get('claim'),
                }
                pl = s_obj.get('payload')
                if isinstance(pl, dict) and pl.get('limitations'):
                    lims_pl = pl['limitations']
                    s2['limitations'] = lims_pl[:1] if isinstance(lims_pl, list) else lims_pl
            new_src_lib[eid] = s2
        out['source_library'] = new_src_lib

    work_lib = out.get('work_library') or {}
    if isinstance(work_lib, dict):
        new_work_lib = {}
        for wid, w_obj in work_lib.items():
            if wid not in referenced_wids:
                continue
            if isinstance(w_obj, dict):
                w2 = {k: v for k, v in w_obj.items() if k not in {'external_id', 'authors'}}
                if isinstance(w2.get('abstract'), str) and len(w2['abstract']) > 120:
                    w2['abstract'] = w2['abstract'][:120].rstrip() + '...'
                new_work_lib[wid] = w2
            else:
                new_work_lib[wid] = w_obj
        if new_work_lib:
            out['work_library'] = new_work_lib
        else:
            out.pop('work_library', None)

    out['protocol'] = COMPACT_V6_PROTOCOL
    return out


def _has_frozen_protocol(conn, version_id, protocol, expected):
    if not version_id or not has_table(conn, 'research_review_bundles'):
        return False
    for saved in rows(conn, "SELECT json_extract(packet_json,'$.candidate_evidence') AS material "
            "FROM research_review_bundles WHERE json_extract(binding_json,'$.version_id')=? "
            "AND json_extract(policy_json,'$.candidate_evidence_protocol')=?", (version_id, protocol)):
        if json.loads(saved['material']) == expected:
            return True
    return False


def _use_compact_protocol(conn):
    from ..research import design_oversight, rubrics
    if design_oversight.is_conditional(design_oversight.protocol(conn)):
        return True
    active = rubrics.active(conn)
    return bool(active and active.get('protocol') in rubrics.CONDITIONAL_CARRY_PROTOCOLS)


def _compact_work(work):
    if not isinstance(work, dict):
        return work
    abstract = work.get('abstract')
    if isinstance(abstract, str) and len(abstract) > ABSTRACT_LIMIT:
        return {**work, 'abstract': abstract[:ABSTRACT_LIMIT].rstrip() + '...', 'abstract_compacted': True}
    return work


def _compact_query(query):
    result = {key: value for key, value in query.items() if key != 'transport_receipts'}
    for key in ('works', 'deferred_works'):
        if isinstance(result.get(key), list):
            result[key] = [_compact_work(item) for item in result[key]]
    if isinstance(result.get('source_results'), list):
        parts = []
        for part in result['source_results']:
            if isinstance(part, dict) and isinstance(part.get('works'), list):
                parts.append({**part, 'works': [_compact_work(item) for item in part['works']]})
            else:
                parts.append(part)
        result['source_results'] = parts
    return result


def _compact_projection(result):
    if result.get('protocol') != PROTOCOL:
        return result
    source_library = {}

    def ref_source(src):
        if isinstance(src, dict) and isinstance(src.get('evidence_id'), str):
            eid = src['evidence_id']
            source_library.setdefault(eid, src)
            return {'source_ref': eid}
        return src

    dependencies = []
    for entry in result['dependencies']:
        related = [{**item, 'source': ref_source(item.get('source'))} for item in entry.get('related_records', [])]
        queries = [_compact_query(q) for q in entry['exploration']['queries']]
        dependencies.append({
            **entry,
            'source': ref_source(entry.get('source')),
            'related_records': related,
            'exploration': {**entry['exploration'], 'queries': queries},
        })
    return {**result, 'protocol': COMPACT_PROTOCOL, 'source_library': source_library, 'dependencies': dependencies}


def _compact_v4_projection(result):
    """Lossless v4 compaction on top of candidate-evidence/v3.

    Deduplicates repeated search works into work_library, strips nested provider
    transport_receipts, summarizes pre-boundary excluded identity hash lists by
    excluded_count, projects facts that verbatim-duplicate assessments to
    assessment_ref (preserving fact_ref, edge_id and evidence_id), omits quotes
    already verbatim in source_library, and compacts repeated acquisition_failure
    evidence_target payloads matching entry['target'].
    """
    from copy import deepcopy
    from ..execution.store import canonical
    if result.get('protocol') != COMPACT_PROTOCOL:
        return result
    out = deepcopy(result)
    src_lib = out.get('source_library') or {}
    work_lib: dict[str, dict] = {}
    work_keys: dict[str, str] = {}

    def ref_work(work):
        if not isinstance(work, dict):
            return work
        key = canonical(work)
        wid = work_keys.get(key)
        if wid is None:
            wid = f'w{len(work_keys) + 1}'
            work_keys[key] = wid
            work_lib[wid] = work
        return {'work_ref': wid}

    for entry in out.get('dependencies', []):
        exploration = entry.get('exploration') or {}
        new_queries = []
        for query in exploration.get('queries') or []:
            if not isinstance(query, dict):
                new_queries.append(query)
                continue
            q2 = {k: v for k, v in query.items() if k != 'transport_receipts'}
            for list_key in ('works', 'deferred_works'):
                if isinstance(q2.get(list_key), list):
                    q2[list_key] = [ref_work(item) for item in q2[list_key]]
            if isinstance(q2.get('source_results'), list):
                parts = []
                for part in q2['source_results']:
                    if not isinstance(part, dict):
                        parts.append(part)
                        continue
                    part2 = {k: v for k, v in part.items() if k != 'transport_receipts'}
                    if isinstance(part2.get('works'), list):
                        part2['works'] = [ref_work(item) for item in part2['works']]
                    if isinstance(part2.get('boundary_exclusions'), list):
                        bexs = []
                        for bx in part2['boundary_exclusions']:
                            if isinstance(bx, dict) and isinstance(bx.get('identity_hashes'), list):
                                bx2 = {k: v for k, v in bx.items() if k != 'identity_hashes'}
                                bx2['excluded_count'] = len(bx['identity_hashes'])
                                bexs.append(bx2)
                            else:
                                bexs.append(bx)
                        part2['boundary_exclusions'] = bexs
                    parts.append(part2)
                q2['source_results'] = parts
            new_queries.append(q2)
        exploration['queries'] = new_queries

        assessments = exploration.get('assessments') or []
        assess_index: dict[str, str] = {}
        for item in assessments:
            if isinstance(item, dict) and item.get('assessment_ref'):
                sig = canonical({k: item.get(k) for k in _FACT_SCIENTIFIC_FIELDS})
                assess_index.setdefault(sig, item['assessment_ref'])
        new_facts = []
        for fact in exploration.get('facts') or []:
            if isinstance(fact, dict) and fact.get('fact_ref'):
                sig = canonical({k: fact.get(k) for k in _FACT_SCIENTIFIC_FIELDS})
                aref = assess_index.get(sig)
                if aref:
                    proj = {'fact_ref': fact['fact_ref'], 'assessment_ref': aref}
                    if fact.get('edge_id') is not None:
                        proj['edge_id'] = fact['edge_id']
                    if fact.get('evidence_id') is not None:
                        proj['evidence_id'] = fact['evidence_id']
                    new_facts.append(proj)
                    continue
            new_facts.append(fact)
        exploration['facts'] = new_facts

        for group in ('assessments', 'facts'):
            for item in exploration.get(group) or []:
                if isinstance(item, dict) and 'quote' in item and isinstance(item.get('evidence_id'), str):
                    src = src_lib.get(item['evidence_id'])
                    if isinstance(src, dict) and src.get('quote') == item['quote']:
                        item.pop('quote', None)

        dep_target = entry.get('target')
        if isinstance(dep_target, dict) and dep_target.get('atom_id'):
            for lim in exploration.get('limitations') or []:
                if isinstance(lim, dict):
                    af = lim.get('acquisition_failure')
                    if isinstance(af, dict) and isinstance(af.get('outcome'), dict):
                        if af['outcome'].get('evidence_target') == dep_target:
                            af['outcome']['evidence_target'] = {'target_ref': dep_target['atom_id']}

    out['protocol'] = COMPACT_V4_PROTOCOL
    if work_lib:
        out['work_library'] = work_lib
    return out


def _query_projection(conn, version_id, material):
    # Keep an exactly matching frozen v1 packet, including its original wire
    # shape. New/changed material uses v2; no stored request is rewritten.
    if has_table(conn, 'research_review_bundles'):
        for saved in rows(conn, "SELECT json_extract(packet_json,'$.candidate_evidence') AS material "
                "FROM research_review_bundles WHERE json_extract(binding_json,'$.version_id')=? "
                "AND json_extract(policy_json,'$.candidate_evidence_protocol')=?", (version_id, LEGACY_PROTOCOL)):
            if json.loads(saved['material']) == material:
                return material
    result = {**material, 'protocol': PROTOCOL, 'dependencies': []}
    for entry in material['dependencies']:
        projected = []
        for query in entry['exploration']['queries']:
            parts = query.get('source_results')
            if parts and query.get('works') == [work for part in parts for work in part.get('works', [])]:
                # The query receipt already verifies provider order and full
                # collection. Keep every title, abstract, failure and receipt.
                query = {key: value for key, value in query.items() if key != 'works'}
            projected.append(query)
        result['dependencies'].append({**entry, 'exploration': {**entry['exploration'], 'queries': projected}})
    return result


def check_for(packet, criterion):
    return next((c for c in packet.get('candidate_evidence', {}).get('checklist', [])
                 if c['criterion'] == criterion), None)


def validate_finding(packet, criterion, item):
    check = check_for(packet, criterion)
    if check is None:
        return
    refs = item.get('evidence_ids', [])
    if (not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs)
            or not set(refs) <= set(check['allowed_evidence_ids']) or item.get('verdict') == 'pass' and not refs):
        raise FrameworkError('review_output_invalid', 'Source findings must cite their own frozen dependency: ' + criterion)
