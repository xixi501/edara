"""Isolated native Proposal evaluation; never imported by the research runtime."""
from __future__ import annotations
import hashlib
import json
from edara.agent.native_proposal_state import derive_proposal_completion, COMPLETION_SCHEMA
from edara.agent.store_v2 import ObjectRef, canonical_bytes, StateStoreError
from .arac_proposal_rules import _judge_prompt, _normal_title, _related_work_title_index, validate_judge_response


def build_packet(store):
    view = store.view()
    control = view.get('run_control','current')
    if not control or control['status']!='completed' or control['completion_ref'] is None:
        return dict(schema_version='edara.native-proposal-evaluation-packet/v1',status='unavailable',
            reason_code='proposal_incomplete',state_ref=view.state_ref.as_dict())
    completion = view.read_object(ObjectRef.parse(control['completion_ref']))
    if completion['schema_version'] != COMPLETION_SCHEMA:
        return dict(schema_version='edara.native-proposal-evaluation-packet/v1',status='unavailable',
            reason_code='evidence_prefix_only',state_ref=view.state_ref.as_dict())
    expected = derive_proposal_completion(view)
    if {k:v for k,v in completion.items() if k!='source_state_ref'} != {k:v for k,v in expected.items() if k!='source_state_ref'}:
        raise StateStoreError('Evaluation requires the current independently verified Proposal.')
    package = view.read_object(ObjectRef.parse(completion['package_ref']))
    # Include the actual formal method and experiment alongside the existing
    # deterministic projection; no evaluator writes missing research content.
    scientific = {name:view.read_object(ObjectRef.parse(completion['material_refs'][name]))
                  for name in ('problem_anchor','hypothesis_set','method','experiment_plan','evidence_view')}
    proposal = package['projection']+'\n\n'+json.dumps(scientific,ensure_ascii=False,sort_keys=True,indent=2)
    titles = {}
    for _,ref in view.references('research_artifacts'):
        if ref.object_schema.startswith('edara.paper-candidate-set/'):
            for item in view.read_object(ref)['candidates']:
                key = _normal_title(item['title'])
                if key:
                    titles.setdefault(key,item['title'])
    return dict(schema_version='edara.native-proposal-evaluation-packet/v1',status='ready',
        state_ref=view.state_ref.as_dict(),completion_ref=control['completion_ref'],
        package_ref=completion['package_ref'],material_refs=completion['material_refs'],
        proposal=proposal,proposal_sha256=hashlib.sha256(proposal.encode()).hexdigest(),
        retrieved_titles=[titles[k] for k in sorted(titles)],
        independent_quality_status='not_run',experiment_status='not_run')


def judge_input(packet, case_root):
    if packet['status']!='ready':
        raise StateStoreError('An incomplete Proposal cannot be submitted as a completed evaluation target.')
    if hashlib.sha256(packet['proposal'].encode()).hexdigest()!=packet['proposal_sha256']:
        raise StateStoreError('Evaluation text differs from its bound proposal.')
    prompt,system = _judge_prompt(packet['proposal'],None,case_root)
    return dict(system=system,prompt=prompt,packet_sha256=hashlib.sha256(canonical_bytes(packet)).hexdigest())


def score_response(packet, response, related_work_gold):
    """ARAC's existing 30 Judge points plus five exact-title recall points.

    Accessibility requires independent verification. Until available it stays
    unverified; a partial sum is never relabelled as a full 40-point score.
    """
    judged = validate_judge_response(response,packet['proposal'])
    gold,duplicates = _related_work_title_index(related_work_gold)
    retrieved = {_normal_title(title) for title in packet['retrieved_titles']}
    matched = sorted(set(gold)&retrieved)
    recall = len(matched)/len(gold)
    related = dict(score=round(5*recall,6),max_score=5,recall=recall,
        matched_titles=[gold[k] for k in matched],duplicate_reference_count=duplicates)
    subtotal = related['score']+sum(p['score'] for p in judged['principles'])+judged['proposal_details']['score']+judged['benchmark_rationality']['score']
    return dict(schema_version='edara.native-proposal-quality/v1',state_ref=packet['state_ref'],
        proposal_sha256=packet['proposal_sha256'],related_work=related,judge=judged,
        verified_subtotal=subtotal,verified_maximum=35,total=None,total_maximum=40,
        benchmark_accessibility=dict(status='not_run',score=None,max_score=5),
        scientific_boundary='Isolated quality diagnosis; no experimental effectiveness claim.')
