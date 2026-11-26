"""Explicit seed metadata survives replay without being admitted as evidence."""
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.materials import staged_documents
from tests.framework.test_policy_bootstrap import factories


def test_seed_titles_remain_metadata_and_replay_is_free(tmp_path):
    source = tmp_path / 'reference-1.md'
    source.write_text('A supplied abstract with bounded observations.', encoding='utf-8')
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    calls = []
    titles = {sha: 'A public study of bounded observations'}
    first = bootstrap(tmp_path / 'topics', 'Seed metadata fixture', files=[source],
        seed_document_titles=titles, **factories(calls))
    workspace = Path(first['workspace'])
    with sqlite3.connect(workspace / 'research.db') as conn:
        documents = staged_documents(conn)
        assert len(documents) == 1 and documents[0]['title'] == titles[sha]
        assert documents[0]['document_sha256'] == sha and not documents[0]['parsed']
        assert conn.execute('SELECT COUNT(*) FROM papers').fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM evidence').fetchone()[0] == 0
        money = conn.execute("SELECT COUNT(*), COALESCE(SUM(json_extract(result_json,'$.cost_microusd')), 0) FROM execution_commands WHERE kind='fake_call'").fetchone()
    frozen = (workspace / 'bootstrap-request.json').read_bytes()
    assert json.loads(frozen)['seed_document_titles'] == titles
    assert bootstrap(tmp_path / 'topics', 'Seed metadata fixture') == first
    assert len(calls) == 2 and (workspace / 'bootstrap-request.json').read_bytes() == frozen
    with sqlite3.connect(workspace / 'research.db') as conn:
        assert conn.execute("SELECT COUNT(*), COALESCE(SUM(json_extract(result_json,'$.cost_microusd')), 0) FROM execution_commands WHERE kind='fake_call'").fetchone() == money
    with pytest.raises(FrameworkError, match='cannot be replaced'):
        bootstrap(tmp_path / 'topics', 'Seed metadata fixture',
            seed_document_titles={sha: 'Changed title'}, **factories(calls))
    assert len(calls) == 2


@pytest.mark.parametrize('titles', [{'invalid-hash': 'Title'}, {'0' * 64: ''}, {'0' * 64: 'Unbound title'}])
def test_invalid_or_unbound_seed_titles_fail_before_model_call(tmp_path, titles):
    calls = []
    with pytest.raises(FrameworkError) as error:
        bootstrap(tmp_path, 'Invalid seed metadata', seed_document_titles=titles, **factories(calls))
    assert error.value.code == 'startup_input_invalid' and calls == []


def test_unversioned_startup_keeps_original_filename_metadata(tmp_path):
    source = tmp_path / 'reference-1.md'
    source.write_text('A supplied abstract.', encoding='utf-8')
    first = bootstrap(tmp_path / 'topics', 'Historical metadata', files=[source], **factories([]))
    workspace = Path(first['workspace'])
    frozen = json.loads((workspace / 'bootstrap-request.json').read_text())
    assert 'seed_document_titles' not in frozen
    assert frozen['seed_inputs'][0]['title'] == 'reference-1'
    assert bootstrap(tmp_path / 'topics', 'Historical metadata') == first
