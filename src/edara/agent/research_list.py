"""List results retain the real response and receipt for each partition."""
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class ListBatch:
    rows: list
    receipt: dict | None
    usage: dict
    raw: dict | None = None
    call_id: str | None = None


def single_batch(rows, receipt, usage):
    return [ListBatch(list(rows), receipt, usage)]


def collect(batches):
    rows, receipts = [], []
    usage = dict(cost_microusd=0, model_calls=0, executor_calls=1, network_requests=0)
    for batch in batches:
        rows.extend(batch.rows)
        if batch.receipt is not None:
            receipts.append(batch.receipt)
        for field in usage:
            if field != 'executor_calls':
                usage[field] += batch.usage[field]
    return rows, receipts, usage


def call_list(model, messages, decode):
    iterator = getattr(model, 'list_calls', None)
    calls = ([(json.loads(messages['prompt']), *model.call(**messages))]
             if iterator is None else iterator(**messages))
    result = []
    for body, payload, receipt, usage in calls:
        rows = decode(body, payload, receipt)
        rows = ordered_rows(body, payload, rows)
        call_ids = getattr(model, 'call_ids', [])
        result.append(ListBatch(rows, receipt, usage, payload, call_ids[-1] if call_ids else None))
    return result


def ordered_rows(body, payload, rows):
    """Order validated results by frozen work, leaving raw response positions intact."""
    if 'source_clauses' in body:
        # Atom construction can still report per-item feedback against these
        # raw positions. Its artifact builder canonicalizes constructed IDs.
        return rows
    elif 'chunks' in body:
        expected = [item['source_index'] for item in body['chunks']]
        identities = [item['source_index'] for item in payload['statements']]
    elif 'candidates' in body:
        expected = [item['candidate_id'] for item in body['candidates']]
        identities = [item['candidate_id'] for item in payload['items']]
    elif 'atoms' in body:
        if 'needs' in payload:
            return sorted(rows, key=lambda row: (row['atom_id'], row['need']))
        expected = [item['atom_id'] for item in body['atoms']]
        identities = [item['atom_id'] for item in payload['items']]
    else:
        expected = [(item['target_atom']['atom_id'], item['statement']['statement_sha256'],
                     item['requested_need']) for item in body['pairs']]
        identities = [(item['target_atom_id'], item['statement_sha256'], item['requested_need'])
                      for item in payload['relations']]
    return [rows[i] for i in sorted(range(len(rows)), key=lambda i: expected.index(identities[i]))]
