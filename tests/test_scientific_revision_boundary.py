"""A no-op reconciliation must not block an unrelated received model answer."""
from types import SimpleNamespace

import pytest

from edara.agent import scientific_revision as revision
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError


def object_ref(kind, schema, char):
    return ObjectRef('boundary-fixture', kind, schema, char * 64, 10)


def boundary_fixture(monkeypatch, *, phase='received', owners=('method',), covered=None):
    finding = object_ref('research_artifact', 'edara.scientific-feasibility-review/v1', 'a')
    prior = object_ref('revision_request', covered or revision.SOURCE_SCHEMA, 'b')
    request = object_ref('model_request', 'edara.model-request/v1', 'c')
    issues = [dict(owner=owner) for owner in owners]
    objects = {
        prior.sha256: dict(origin=dict(record_ref=finding.as_dict())),
        request.sha256: dict(operation_id='unrelated-author:model:0'),
    }
    view = SimpleNamespace(
        state_ref=StateRef('boundary-fixture', 10, 'd' * 64),
        references=lambda name: [('prior', prior)] if name == 'revision_requests' and covered else [],
        read_object=lambda ref: objects[ref.sha256],
    )
    def unexpected_write(*args, **kwargs):
        pytest.fail('No-op or blocked reconciliation must not write to the store.')
    store = SimpleNamespace(view=lambda: view, put_object=unexpected_write, commit=unexpected_write)
    monkeypatch.setattr('edara.agent.turn_state.pending_turn', lambda _: None)
    monkeypatch.setattr(revision, 'findings', lambda _: [({}, finding, issues)])
    monkeypatch.setattr('edara.agent.model_recovery.active_calls', lambda _: [
        ('active', dict(phase=phase, request_ref=request.as_dict()))])
    monkeypatch.setattr('edara.agent.preparation_holds.held_invocations', lambda _: set())
    return store, finding


@pytest.mark.parametrize('phase', ['prepared', 'received', 'dispatched'])
@pytest.mark.parametrize('covered', [revision.SCHEMA, revision.MIXED_SCHEMA, revision.SOURCE_SCHEMA])
def test_covered_findings_do_not_block_unrelated_model_work(monkeypatch, phase, covered):
    store, _ = boundary_fixture(monkeypatch, phase=phase, covered=covered)
    assert revision.reconcile(store, created_at='2026-10-09T00:00:00Z') is False


@pytest.mark.parametrize('owners', [('budget',), ('engineering',), ('method', 'engineering')])
def test_non_scientific_findings_do_not_block_unrelated_model_work(monkeypatch, owners):
    store, _ = boundary_fixture(monkeypatch, owners=owners)
    assert revision.reconcile(store, created_at='2026-10-09T00:00:00Z') is False


def test_empty_findings_do_not_block_unrelated_model_work(monkeypatch):
    store, _ = boundary_fixture(monkeypatch)
    monkeypatch.setattr(revision, 'findings', lambda _: [])
    assert revision.reconcile(store, created_at='2026-10-09T00:00:00Z') is False


@pytest.mark.parametrize('phase', ['prepared', 'received', 'dispatched'])
@pytest.mark.parametrize('owners', [('method',), ('method', 'budget')])
def test_new_scientific_findings_keep_the_real_model_boundary(monkeypatch, phase, owners):
    store, _ = boundary_fixture(monkeypatch, phase=phase, owners=owners)
    with pytest.raises(StateStoreError, match='Unresolved unrelated model work'):
        revision.reconcile(store, created_at='2026-10-09T00:00:00Z')


def test_pending_turn_defers_reconciliation_without_reading_findings(monkeypatch):
    store, _ = boundary_fixture(monkeypatch)
    monkeypatch.setattr('edara.agent.turn_state.pending_turn', lambda _: {'turn_id': 'pending'})
    def unexpected_findings(_):
        pytest.fail('An unfinished decision must retain ownership of the next action.')
    monkeypatch.setattr(revision, 'findings', unexpected_findings)
    assert revision.reconcile(store, created_at='2026-10-09T00:00:00Z') is False


def test_transition_still_checks_the_model_boundary(monkeypatch):
    store, _ = boundary_fixture(monkeypatch)
    with pytest.raises(StateStoreError, match='Unresolved unrelated model work'):
        revision.validate_transition(store.view(), None, None)
