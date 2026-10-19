"""Derive unresolved extraction ownership from existing packages and operations."""
import json

from ..domain.contracts import FrameworkError
from .science_sources import digest


def document_key(data):
    return digest({'raw_sha256':data['raw']['sha256'], 'text_sha256':data['text']['sha256'], 'parser':data['parser']})


def unresolved(repo, db, target_id):
    from .research_progress import lineage_for
    lineage = lineage_for(repo, db, target_id)
    owners = [r[0] for r in db.execute('SELECT run_id FROM research_run_bindings WHERE lineage_id=?', (lineage,))] if lineage else [repo.run_id]
    result = []
    for owner in owners:
        for row in db.execute("SELECT o.operation_id,o.task_id,o.hold,p.data FROM operations o "
                "JOIN tasks t ON t.run_id=o.run_id AND t.task_id=o.task_id "
                "JOIN packages p ON p.run_id=t.run_id AND p.task_id=t.task_id "
                "WHERE o.run_id=? AND o.phase IN ('outcome_unknown','dispatching','not_sent','received_unsettled') AND o.kind IN ('model','summary') "
                "AND json_extract(t.data,'$.work_kind')='extract' AND json_extract(t.data,'$.target_id')=?",
                (owner, target_id)):
            from .model_recovery_adapter import binding
            phase = db.execute('SELECT phase FROM operations WHERE operation_id=?',(row['operation_id'],)).fetchone()[0]
            if phase != 'outcome_unknown' and binding(db,row['operation_id']) is None:
                continue
            package = json.loads(row['data'])
            keys = []
            for identity in package['document_ids']:
                document = db.execute('SELECT data FROM documents WHERE run_id=? AND document_id=?', (owner, identity)).fetchone()
                if document is None:
                    raise FrameworkError('identity_conflict', 'Unresolved extraction lost its original document')
                keys.append(document_key(json.loads(document[0])))
            result.append({'run_id':owner,'operation_id':row['operation_id'],'task_id':row['task_id'],
                           'held_microusd':row['hold'],'document_keys':sorted(set(keys))})
    return result


def blocked_documents(repo, db, target_id):
    facts = unresolved(repo, db, target_id)
    if not facts:
        return set(), []
    keys = {k for fact in facts for k in fact['document_keys']}
    return {d.document_id for d in repo._target_documents(db, target_id)
            if document_key(d.model_dump(mode='json')) in keys}, facts


def conflicts(repo, db, task, package):
    if task.work_kind != 'extract':
        return []
    keys = set()
    for identity in package.document_ids:
        row = db.execute('SELECT data FROM documents WHERE run_id=? AND document_id=?', (repo.run_id, identity)).fetchone()
        if row is None:
            raise FrameworkError('identity_conflict', 'Extraction lost its frozen document')
        keys.add(document_key(json.loads(row[0])))
    from .model_recovery_adapter import binding
    return [fact for fact in unresolved(repo, db, task.target_id) if keys.intersection(fact['document_keys'])
            and not (fact['run_id']==repo.run_id and fact['task_id']==task.task_id and binding(db,fact['operation_id']) is not None)]


def require_disjoint(repo, db, task, package):
    pending = conflicts(repo, db, task, package)
    if pending:
        raise FrameworkError('unresolved_extraction', 'Unresolved extraction response owns overlapping source content; preserve operation and hold: '
                             + ', '.join(f['operation_id'] for f in pending))
