from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.document_identity import assess, require_verified
from edara.framework.bench import aiib
from tests.framework.test_aiib_native import prepared


def test_identity_uses_header_and_not_a_matching_reference_in_body():
    reference = {'title':'Measuring Adaptive Allocation', 'doi':'10.1234/allocation'}
    observed = {'first_page':'Measuring Adaptive Allocation\n10.1234/allocation\nAbstract\nA different title in the body.'}
    assert require_verified(assess(reference, observed, 'a'*64))['status'] == 'verified'
    unrelated = {'first_page':'A Different Research Study\nAbstract\nMeasuring Adaptive Allocation 10.1234/allocation',
                 'metadata':{'Title':'A Different Research Study'}}
    report = assess(reference, unrelated, 'a'*64)
    assert report['status'] == 'conflict'
    with pytest.raises(FrameworkError) as blocked:
        require_verified(report)
    assert blocked.value.diagnostics['automatic_replacement'] is False


def test_identity_missing_text_and_identifier_disagreement_are_not_verified():
    reference = {'title':'A Prospective Design', 'arxiv_id':'2401.00001'}
    assert assess(reference, {'first_page':''}, 'a'*64)['status'] == 'needs_confirmation'
    assert assess(reference, {'first_page':'A Prospective Design\n2401.00002\nAbstract'}, 'a'*64)['status'] == 'conflict'


def test_parser_preserves_explicit_virtual_environment_interpreter(tmp_path, monkeypatch):
    import json
    import sys
    from types import SimpleNamespace
    from edara.framework.p1a import document_identity
    interpreter = tmp_path / 'python'
    interpreter.symlink_to(sys.executable)
    source = tmp_path / 'paper.pdf'
    source.write_bytes(b'local fixture')
    def run(command, **kwargs):
        assert command[0] == str(interpreter)
        assert command[1] == '-I'
        assert 'HOME' not in kwargs['env']
        return SimpleNamespace(stdout=json.dumps({'first_page':'A Prospective Design\nAbstract'}))
    monkeypatch.setattr(document_identity.subprocess, 'run', run)
    assert document_identity.inspect_document(source, {'title':'A Prospective Design'}, python=interpreter)['status'] == 'verified'


def test_conflicting_seed_cannot_create_paid_bootstrap(prepared, tmp_path, monkeypatch):
    original = prepared.read_bytes()
    entry = aiib.load_batch(prepared)['entries'][0]
    monkeypatch.setattr(aiib, 'inspect_document', lambda path, ref, **kwargs:
        assess(ref, {'first_page':'A Different Research Study\nAbstract',
                     'metadata':{'Title':'A Different Research Study'}}, aiib.sha256(path)))
    with pytest.raises(FrameworkError, match='identity needs'):
        aiib.bootstrap_case(prepared, entry, tmp_path/'new-run', {}, mode='live')
    assert not (tmp_path/'new-run').exists()
    assert prepared.read_bytes() == original
