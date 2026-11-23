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
COMPACT_PROTOCOLS = frozenset({COMPACT_PROTOCOL, COMPACT_V4_PROTOCOL})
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
    return _compact_v4_projection(compact_v3)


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
    if design_oversight.protocol(conn) == design_oversight.CONDITIONAL:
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
