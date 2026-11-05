"""Bounded organization of independent atomic reviews; R2 owns calls and recovery."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..domain.review_packet import ReviewPacket
from ..execution.store import canonical, digest
from .models import EdgeCriticOutput

PROTOCOL = 'cross-relation-review-batch/v1'
MAX_ITEMS = 4


def batch_schema(packet):
    """Keyed judgments make missing-field recovery retain every completed item."""
    items = packet.get('items', {})
    if packet.get('protocol') != PROTOCOL or not isinstance(items, dict) or not 1 <= len(items) <= MAX_ITEMS:
        raise FrameworkError('cross_review_input_invalid', 'A review batch requires one to four bound packets')
    targets = set()
    for identity, value in items.items():
        bound = ReviewPacket.model_validate(value)
        artifact = bound.artifact
        if bound.target_kind != 'cross_relation' or artifact['relation']['edge_id'] != identity:
            raise FrameworkError('cross_review_input_invalid', 'Each judgment must bind its original relation packet')
        targets.add(canonical(artifact['evidence_target']))
    if len(targets) != 1:
        raise FrameworkError('cross_review_input_invalid', 'Relations cannot cross target scopes')
    item = EdgeCriticOutput.model_json_schema()
    definitions = item.pop('$defs', {})
    return {'type': 'object', 'properties': {'assessments': {'type': 'object',
        'properties': {identity: item for identity in items}, 'required': list(items),
        'additionalProperties': False}}, 'required': ['assessments'], 'additionalProperties': False,
        '$defs': definitions}


def _persist(critic, item, output, child):
    from ..execution.context import require_job
    from ..p1a.db import now
    db = critic.db
    require_job(db.conn, child, publish=True)
    identity, packet = item['edge_id'], item['packet']
    findings = [finding.model_dump(mode='json') for finding in output.findings]
    findings.append({'code': 'review_packet', 'message': packet['packet_id']})
    review_id = 'rev-' + digest({'kind': 'cross_relation', 'target': identity,
        'sha': item['target_sha256'], 'verdict': output.verdict, 'findings': findings,
        'scores': output.scores, 'reviewer': critic.reviewer})[:24]
    db.execute('INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,'
        'verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
        (review_id, item['paper_id'], 'cross_relation', identity, item['target_sha256'], output.verdict,
         canonical(findings), critic.reviewer, canonical(output.scores), now()))
    db.execute('UPDATE p2_cross_edges SET status=? WHERE edge_id=?',
        ('admitted' if output.verdict in {'accepted', 'accepted_with_limits'} else 'rejected', identity))
    receipt = {'edge_id': identity, 'review_id': review_id, 'verdict': output.verdict,
        'packet_id': packet['packet_id'], 'job_id': child, 'call_id': getattr(critic.client, 'last_call_id', None)}
    return receipt


def review_pending(critic, target, pending, parent):
    from .agents import EDGE_CRITIC_SYSTEM
    from ..policy.entrypoints import finish_job
    from ..p1a.client import ModelOutputError
    from ..execution.output_catalog import semantic_failure
    db = critic.db
    remaining = {item['edge_id']: item for item in pending}
    results = []
    # Resume frozen groups first, even when only some receipts remain unpublished.
    # New source hits cannot change a prepared operation's wire or identity.
    groups = []
    for saved in db.fetchall("SELECT kind,payload FROM jobs WHERE parent_job_id=? "
                             "AND kind IN ('edge_critic','edge_critic_batch') ORDER BY rowid", (parent,)):
        payload = json.loads(saved['payload'])
        prompt = json.loads(payload['user'])
        packets = prompt.get('items', {}) if saved['kind'] == 'edge_critic_batch' else {payload['target_id']: prompt}
        overlap = set(packets) & remaining.keys()
        if not overlap:
            continue
        if any(packets[key] != remaining[key]['packet'] for key in overlap):
            raise FrameworkError('cross_review_input_conflict', 'Prepared reviews cannot change their bound materials')
        groups.append((saved['kind'], payload['system'], payload['user'], payload['target_id'],
                       [remaining.pop(key) for key in packets if key in remaining]))
    while remaining:
        keys = list(remaining)[:MAX_ITEMS]
        while True:
            items = [remaining[key] for key in keys]
            if len(keys) == 1:
                kind, system, prompt, identity = 'edge_critic', EDGE_CRITIC_SYSTEM, canonical(items[0]['packet']), keys[0]
            else:
                kind = 'edge_critic_batch'
                system = EDGE_CRITIC_SYSTEM + '\nAssess each supplied ReviewPacket independently. Return assessments keyed by its edge ID. Do not transfer findings between packets.'
                prompt = canonical({'protocol': PROTOCOL, 'items': {i['edge_id']: i['packet'] for i in items}})
                identity = 'cross-batch-' + digest(json.loads(prompt))[:24]
            prepare = getattr(critic.client, 'prepare_json', None)
            try:
                if prepare:
                    prepare(system, prompt, kind=kind, job_id=parent)
                break
            except FrameworkError as error:
                if len(keys) == 1 or error.code not in {'context_capacity'}:
                    raise
                keys = keys[:-1]
        groups.append((kind, system, prompt, identity, items))
        for key in keys:
            remaining.pop(key)
    for kind, system, prompt, identity, items in groups:
        child, raw = critic._call(system, prompt, parent, kind, identity)
        try:
            if kind == 'edge_critic_batch':
                from ..execution.output_catalog import contract_for_call
                from jsonschema import Draft202012Validator
                # Live clients already validate/recover through R2; fixed clients
                # must obey exactly the same frozen identity domain.
                Draft202012Validator(contract_for_call(kind, prompt).output_schema).validate(raw)
                outputs = {i['edge_id']: EdgeCriticOutput.model_validate(raw['assessments'][i['edge_id']]) for i in items}
            else:
                outputs = {items[0]['edge_id']: EdgeCriticOutput.model_validate(raw)}
        except Exception as error:
            raise semantic_failure(db, critic.client, ModelOutputError('Cross-edge Critic output violates its contract: ' + str(error)), 'p1b-consumer/v1') from error
        receipts = []
        with db.transaction():
            for item in items:
                receipts.append(_persist(critic, item, outputs[item['edge_id']], child))
            finish_job(db, child, result={'protocol': PROTOCOL, 'reviews': receipts} if kind == 'edge_critic_batch' else receipts[0])
        for receipt in receipts:
            db.event('p1b', 'cross_relation_reviewed', receipt['edge_id'], receipt)
        results.extend(receipts)
    return results
