"""Partially admitted sources remain visible without becoming scientific inputs."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.p1a.db import now
from edara.framework.policy.atom_evidence import limits
from edara.framework.policy.offers import offers_from_view, reference_catalog
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.search_obligations import basis_projection
from tests.framework.test_research_versions import research
from tests.framework.test_search_obligations import enable


@pytest.mark.parametrize('review_status', ['not_reviewed', 'rejected', 'insufficient'])
def test_partial_source_observation_is_read_only_and_excludes_unqualified_atoms(research, review_status):
    db, service, _ = enable(research)
    original_error = 'Linker referenced an endpoint outside the frozen input'
    with db.transaction() as conn:
        conn.execute('UPDATE evidence SET review_status=? WHERE evidence_id IN (?,?)', (review_status, 'e1', 'e2'))
        conn.execute("UPDATE evidence SET kind='statement' WHERE evidence_id='e2'")
        conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES('qualified-control','p','s','atom','A source-bound observation.','{}','Observed a bounded effect.','admitted','accepted_with_limits',?)", (now(),))
        conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,error,created_at) VALUES('original-linker','p','link','p1a','blocked','{}',?,?)", (original_error, now()))
    before_rows = [dict(r) for r in db.fetchall('SELECT * FROM evidence ORDER BY evidence_id')]
    with execution_scope(db, kind='partial-source-observation-fixture',
                         config={'mode': 'fake', 'atom_evidence_limits': limits()}, budget_microusd=100_000) as execution:
        before_changes = db.conn.total_changes
        db.conn.execute('PRAGMA query_only=ON')
        try:
            view = snapshot(db.conn, execution_id=execution['execution_id'])
            assert {e['evidence_id'] for e in view['evidence']} == {'e1', 'e2', 'qualified-control'}
            assert view['evidence_bindings']['e1'] == 'unavailable:evidence_not_admissible'
            assert view['evidence_bindings']['e2'] == 'unavailable:evidence_not_admissible'
            assert [t['atom_id'] for t in view['atom_evidence_targets']] == ['qualified-control']
            atoms = [o for o in offers_from_view(view) if o.operation == 'atom_evidence']
            assert atoms and {o.parameters['identity'] for o in atoms} == {'qualified-control'}
            catalog = reference_catalog(view)
            assert not any(c['kind'] == 'evidence' and c['id'] in {'e1', 'e2'} for c in catalog.values())
            rejected_basis = basis_projection(db.conn, {'evidence': [{'evidence_id': 'e1'}]})
            assert rejected_basis['atoms']['completed'] == 0
            assert 'technical_basis_unbound' in rejected_basis['blocking_reasons']
            with pytest.raises(FrameworkError) as error:
                service._evidence('e1')
            assert error.value.code == 'evidence_not_admissible'
            assert db.conn.total_changes == before_changes
            assert db.fetchone("SELECT error FROM jobs WHERE job_id='original-linker'")['error'] == original_error
            assert [dict(r) for r in db.fetchall('SELECT * FROM evidence ORDER BY evidence_id')] == before_rows
            assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == 0
        finally:
            db.conn.execute('PRAGMA query_only=OFF')
