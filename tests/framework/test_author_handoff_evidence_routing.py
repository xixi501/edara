"""Cleared evidence_needed handoffs retain prior refs, guide offers, and guard selection."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest, initialize
from edara.framework.policy.author_review import (
    author_material_waits, author_work_fingerprint, reject_repeated_author,
)
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.offers import OfferSelection, compile_selection, offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.models import ExecutionContext, VersionRequest
from tests.framework.test_author_basis_routing import searched
from tests.framework.test_policy_science import _decision, _job
from tests.framework.test_research_versions import approve, idea_request, promotion, research
from tests.framework.test_search_obligations import atom_search


def _insert_admitted_evidence(db, *, evidence_id='e3', claim='A newly admitted benchmark slice.'):
    db.execute(
        "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        ('p-' + evidence_id, 'Paper ' + evidence_id, 'fixture', 'raw-' + evidence_id, 'fixture',
         'fake', 'parsed', 'now'),
    )
    db.execute(
        "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) "
        "VALUES(?,?,?,?,?,?,1,1,?)",
        ('s-' + evidence_id, 'p-' + evidence_id, 1, 'Methods', claim, 'text-' + evidence_id, 'now'),
    )
    db.execute(
        "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (evidence_id, 'p-' + evidence_id, 's-' + evidence_id, 'atom', claim,
         json.dumps({'claim': claim, 'scope': 'benchmark'}), claim, 'admitted', 'accepted_with_limits', 'now'),
    )
    db.conn.commit()


def _record_evidence_needed_handoff(db, *, science, version, observation, packet, job_id='handoff-job', step_id='handoff-step'):
    decision = {'action': 'author_artifact', 'target_version': version['version_id']}
    job = _job(db, job_id)
    science._receipt(
        'author-packet:' + job,
        {'protocol': 'author-packet/v1', 'job_id': job, 'decision_sha256': digest(decision)},
        {'packet': deepcopy(packet), 'packet_sha256': digest(packet)},
    )
    result = {
        'status': 'needs_policy',
        'version_id': version['version_id'],
        'author_result': 'unchanged',
        'author_work_fingerprint': author_work_fingerprint(packet),
        'handoff': {
            'base_version_id': version['version_id'],
            'needs_policy': 'evidence_needed',
            'reason': 'Substantive repair requires a documented benchmark split and resource evidence.',
        },
    }
    db.execute(
        "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
        "observation_json,action,decision_json,action_job_id,status,result_json,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (step_id, 'test-run', 1, step_id, observation['observation_sha256'],
         json.dumps(observation), 'author_artifact', json.dumps(decision), job, 'done', json.dumps(result), 'now'),
    )
    db.conn.commit()
    return step_id


def _method_handoff_case(research):
    db, service, contract = searched(research)
    initialize(db.conn)
    ensure_schema(db)
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'])
    db.execute("UPDATE p2_gaps SET evidence_ids='[\"e1\"]' WHERE gap_id='g'")
    db.conn.commit()
    atom_search(db, 'e1')
    idea = service.create_version(idea_request(contract, payload={
        'title': 'Bounded contrast', 'gap_id': 'g', 'operator': 'measurement',
        'mechanism': 'Measure the bridge under two contrasting conditions.',
        'prediction': 'The contrast changes the observable outcome.',
        'falsifier': 'The outcome does not change under the contrast.',
        'evidence_ids': ['e1'], 'mechanism_ids': [], 'rq_ids': ['rq-1'],
    }))
    approve(db, service, idea)
    service.promote(promotion(service, idea, key='promote-idea'))
    method = service.create_version(VersionRequest(
        artifact_id='method-doc', kind='method', expected_head=None,
        topic_contract_version=contract['version_id'], dependency_version_ids=(idea['version_id'],),
        idempotency_key='create-method', reason='Draft initial method',
        execution_context=ExecutionContext(source='test', actor='author'),
        payload={'title': 'Method Draft', 'steps': ['Compare baselines'], 'validation': ['Measure gap'],
                 'required_evidence': ['e1']},
    ))
    view = snapshot(db.conn)
    problem_ids = [p['problem_id'] for p in view['problems'][:1]] or ['rq-1']
    packet = {
        'base_version_id': method['version_id'],
        'target': method['payload'],
        'upstream': [{'version_id': idea['version_id'], 'kind': 'idea', 'payload': idea['payload']}],
        'evidence': [service._evidence('e1')],
        'materials': [],
        'topic': {'version_id': contract['version_id']},
        'problems': [p for p in view['problems'] if p['problem_id'] in problem_ids],
        'task': {'proposed_change': 'Add verified benchmark protocol.', 'problem_ids': problem_ids,
                 'strategy': {'kind': 'scientific_revision', 'mechanism': 'Add missing evidence'}},
        'mandate_version': view['mandate']['version_id'],
    }
    _record_evidence_needed_handoff(db, science=science, version=method, observation=view, packet=packet)
    return db, service, contract, method, packet


def test_author_basis_wait_stays_closed_until_new_ready_evidence_exists(research):
    db, service, _, method, packet = _method_handoff_case(research)
    assert [w['version_id'] for w in snapshot(db.conn)['author_material_waits']['items']] == [method['version_id']]
    # Admitting an unsearched evidence item does not supply new ready evidence for author_basis.
    _insert_admitted_evidence(db, evidence_id='e_unsearched', claim='Unsearched admitted evidence.')
    still_waiting = snapshot(db.conn)
    assert [w['version_id'] for w in still_waiting['author_material_waits']['items']] == [method['version_id']]
    revise = next(o for o in offers_from_view(still_waiting)
                  if o.action == 'author_artifact' and o.operation == 'revise' and o.target_version == method['version_id'])
    assert not revise.enabled and 'author_material_required' in revise.blocking_reasons

    # Admitting + atom-searching a new evidence item produces new ready_evidence_ids and clears the wait.
    _insert_admitted_evidence(db, evidence_id='e3')
    atom_search(db, 'e3')
    cleared_view = snapshot(db.conn)
    waits = cleared_view['author_material_waits']
    assert waits['items'] == []
    assert method['version_id'] in waits['cleared_by_version']
    assert waits['cleared_by_version'][method['version_id']]['supplied_evidence_ids'] == ['e1']

    # Re-trying revise with only previously supplied e1 is blocked before dispatch with actionable new aliases.
    revise = next(o for o in offers_from_view(cleared_view)
                  if o.action == 'author_artifact' and o.operation == 'revise' and o.target_version == method['version_id'])
    assert revise.enabled
    old_alias = next(k for k, v in revise.catalog.items() if v.get('kind') == 'evidence' and v.get('id') == 'e1')
    new_alias = next(k for k, v in revise.catalog.items() if v.get('kind') == 'evidence' and v.get('id') == 'e3')
    assert old_alias in revise.summary and new_alias in revise.summary
    prob_aliases = [k for k, v in revise.catalog.items() if v.get('kind') == 'problem'][:1]
    base_task = {
        'problem_refs': prob_aliases,
        'evidence_refs': [old_alias],
        'change': 'Incorporate newly admitted benchmark evidence.',
        'approach': 'Use newly admitted resource evidence.',
        'expected_information': 'Resolved benchmark specification.',
    }
    with pytest.raises(FrameworkError) as exc_info:
        compile_selection(revise, OfferSelection(offer_id=revise.offer_id, reason='Revise method', research_task=base_task))
    assert exc_info.value.code == 'invalid_policy_selection'
    assert exc_info.value.diagnostics['failures'][0]['correctable'] is True
    assert new_alias in exc_info.value.diagnostics['failures'][0]['expected']['include_at_least_one_new_evidence_ref_from']

    # Including the new evidence alias passes both compile_selection and reject_repeated_author.
    decision = compile_selection(revise, OfferSelection(
        offer_id=revise.offer_id, reason='Revise method with newly admitted evidence',
        research_task={**base_task, 'evidence_refs': [old_alias, new_alias]},
    ))
    assert 'e3' in decision.evidence_refs
    updated_packet = {**packet, 'evidence': [service._evidence('e1'), service._evidence('e3')]}
    reject_repeated_author(db.conn, updated_packet, 'new-author-job')

    # Direct reject_repeated_author with unchanged packet still surfaces the supplied evidence_ids hint.
    with pytest.raises(FrameworkError, match='supplied evidence_ids=\\[e1\\]'):
        reject_repeated_author(db.conn, packet, 'new-author-job')
