"""Recorded normalization and repair differences bind the original saved calls."""
from copy import deepcopy
import json
from types import SimpleNamespace
import pytest
from edara.agent import output_composition as c
from edara.agent.proposal_response_protocol import VERSION
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError, digest


def fixture(monkeypatch, *, outside=False):
    old = dict(payload=dict(description='scientific original', formalism='too long'))
    new = deepcopy(old)
    new['payload']['formalism'] = 'short'
    if outside:
        new['payload']['description'] = 'a changed scientific mechanism'
    feedback = dict(feedback_id='f', errors={'/payload/formalism [maxLength]':'bounded text required'})
    body = dict(operation='design_method', response_contract=dict(schema_version=VERSION),
        output_correction=dict(feedback_id='f', previous_output=old, allowed_paths=['/payload/formalism']))
    objects = {}
    def ref(name, value):
        r = ObjectRef('fixture', name, 'fixture/v1', digest(value), len(json.dumps(value)))
        objects[r] = value
        return r
    request = ref('request', dict(prompt=json.dumps(body)))
    response = ref('response', new)
    fref = ref('output_feedback', feedback)
    call = dict(request_ref=request.as_dict(), response_ref=response.as_dict())
    state = StateRef('fixture', 1, 'a'*64)
    view = SimpleNamespace(state_ref=state, state_ref_at=lambda seq:state,
        get=lambda group,key:call if group=='model_calls' else feedback,
        reference=lambda group,key:fref, read_object=lambda r:objects[r])
    monkeypatch.setattr(c, 'raw_payload', lambda view,key:deepcopy(new))
    monkeypatch.setattr(c, 'scientific_prompt', lambda view,request:request['prompt'])
    monkeypatch.setattr('edara.agent.output_feedback.previous_output', lambda view,feedback:deepcopy(old))
    return view, feedback, new


@pytest.mark.parametrize('outside', [False, True])
def test_full_repair_difference_is_recorded_and_recomputed(monkeypatch, outside):
    view, feedback, raw = fixture(monkeypatch, outside=outside)
    before = deepcopy(raw)
    payload, record = c.normalized_output(view, 'new', 'design_method', feedback=feedback)
    assert record['schema_version'] == c.SCOPED_SCHEMA and record['changes'] == []
    assert bool(record['repair_scope']['out_of_scope']) is outside
    assert c.verify_normalization(view, record) == payload == before == raw
    tampered = deepcopy(record)
    tampered['repair_scope']['allowed_paths'] = ['/payload']
    with pytest.raises(StateStoreError, match='difference record'):
        c.verify_normalization(view, tampered)


def test_record_cannot_change_the_original_state_or_draft(monkeypatch):
    view, feedback, raw = fixture(monkeypatch)
    _, record = c.normalized_output(view, 'new', 'design_method', feedback=feedback)
    record['source_state_ref']['sha256'] = 'b'*64
    with pytest.raises(StateStoreError, match='historical source'):
        c.verify_normalization(view, record)


def test_v9_multilevel_budget_ancestry_is_not_reset(monkeypatch):
    from edara.agent import stage_checkpoints as cp
    monkeypatch.setattr(cp, 'continuation_refs', lambda view:[(10,'new')])
    view = SimpleNamespace(continuation_metadata=lambda ref:dict(
        schema_version='edara.checkpoint-continuation/v9', parent_scope='previous',
        source_ancestor_scopes=['original-owner', 'earlier', 'previous']))
    assert cp.ancestor_scopes(view) == ['original-owner', 'earlier', 'previous']
