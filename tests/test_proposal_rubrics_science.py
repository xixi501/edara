"""Same-call scientific ratings, immutable inputs and legacy compatibility."""
from copy import deepcopy
import json
import pytest

from edara.agent import proposal_rubrics as r, scientific_definition as c
from edara.agent.preparation import artifact_sha256 as digest
from edara.agent.store_v2 import ObjectRef, StateStoreError


def ratings():
    return [dict(dimension=d, level='stage_adequate', reason='The finite scope has a checkable basis.')
            for d in ('prb', 'bas', 'att', 'dat', 'ana', 'res', 'val')]


def fixture():
    from proposal_fixture import MemoryWorkspace, PROPOSER_IDENTITY, _model_receipt
    from test_proposal_rubrics import conditional_sources, rows
    from test_scientific_feasibility import definition, sources
    from edara.agent.proposal_evidence_v5 import build
    workspace = MemoryWorkspace()
    values = sources()
    values['evidence'] = build(*conditional_sources())
    refs = {}
    for key, value in values.items():
        sha = workspace.write_json(value)['sha256']
        refs[key] = ObjectRef('run-test', 'research_artifact', value.get('schema_version', 'edara.test/v1'), sha, 1).as_dict()
    coverage = {}
    receipt = _model_receipt(PROPOSER_IDENTITY, role='research_proposer', label='source-author')
    for key in ('hypothesis', 'method'):
        alignment = rows()
        for row in alignment:
            row['paths'] = ['/unit']
        record = r.bind_alignment(stage=r.stage_view(r.configuration(), key), artifact=values[key],
            payload=values[key], rows=alignment, evidence_view=values['evidence'], receipt=receipt)
        coverage[key] = dict(source_sha256=refs[key]['sha256'], author_sha256=refs[key]['sha256'], alignment=record)
    data = c.validate_input(dict(schema_version=c.INPUT_V2, sources=refs,
        experiment_commitment=definition()['experiment_commitment'], proposal_rubrics=r.stage_view(r.configuration(), 'review'),
        author_alignments=coverage))
    return workspace, data, values


def test_science_define_and_review_use_same_frozen_rule_without_duplicate_author_table():
    from proposal_fixture import PROPOSER_IDENTITY, REVIEWER_IDENTITY, _model_receipt, _execute
    from test_scientific_feasibility import definition
    from edara.agent.scientific_skills import ScientificSkill, DEFINITION_CONTRACT
    workspace, data, values = fixture()
    requests = []
    class Model:
        def __init__(self, reviewer=False): self.reviewer = reviewer
        def call(self, *, system, prompt):
            body = json.loads(prompt)
            requests.append(body)
            payload = (dict(outcome='pass', issues=[], rationale='Finite comparison is supported.', ratings=ratings())
                if self.reviewer else {k: definition()[k] for k in DEFINITION_CONTRACT})
            receipt = _model_receipt(REVIEWER_IDENTITY if self.reviewer else PROPOSER_IDENTITY,
                role='research_reviewer' if self.reviewer else 'research_proposer', label=body['operation'])
            return payload, receipt, dict(cost_microusd=0, model_calls=1, executor_calls=1, network_requests=0)
    input_sha = workspace.write_json(data)['sha256']
    author = ScientificSkill(workspace, 'science.define', model=Model(), identity=PROPOSER_IDENTITY, rubrics=r.configuration())
    done = _execute(author, dict(input_sha256=input_sha, definition_sha256='0'*64))
    scientific = workspace.read_json(done['outputs']['record_sha256'])
    assert scientific['schema_version'] == c.DEFINITION
    reviewer = ScientificSkill(workspace, 'science.review', model=Model(True), identity=REVIEWER_IDENTITY, rubrics=r.configuration())
    result = _execute(reviewer, dict(input_sha256=input_sha, definition_sha256=digest(scientific)))
    review = workspace.read_json(result['outputs']['record_sha256'])
    assert review['schema_version'] == c.REVIEW_V2
    assert review['assessment']['ratings'] == ratings()
    assert review['assessment']['model_receipt_sha256'] in result['output_artifact_sha256']
    assert len(requests) == 2
    assert requests[0]['output_contract'] == DEFINITION_CONTRACT
    for body in requests:
        assert body['proposal_rubrics'] == data['proposal_rubrics']
        assert body['author_alignments'] == data['author_alignments']
    assert 'criterion_id' in requests[1]['output_contract']['issues'][0]


@pytest.mark.parametrize('field', ['source_sha256', 'author_sha256', 'evidence_view_sha256', 'rubrics_sha256'])
def test_scientific_input_rejects_stale_source_or_rule_coverage(field):
    _, data, _ = fixture()
    row = data['author_alignments']['method']
    (row if field in row else row['alignment'])[field] = 'f'*64
    with pytest.raises(StateStoreError): c.validate_input(data)


def test_ratings_never_cancel_a_located_blocker_or_change_issue_identity():
    from edara.agent.proposal_rubrics_native import assessment
    from edara.agent.scientific_dialogue import issue_id
    _, data, _ = fixture()
    issue = dict(code='contrast', owner='method', source='method', path='/unit', message='Explain the unit.',
                 criterion_id='ana-01', required_change='Bind the independent unit.')
    review = dict(schema_version=c.REVIEW_V2, input_sha256=digest(data), definition_sha256='b'*64,
        model_receipt_sha256='c'*64, outcome='scientific_revision', issues=[issue], rationale='A real blocker.',
        assessment=assessment(data, 'b'*64, 'c'*64, ratings()))
    c.validate_review(review)
    assert issue_id(issue) == issue_id(dict(issue, criterion_id='ana-02', message='Different prose.'))
    review['outcome'] = 'pass'
    with pytest.raises(StateStoreError, match='issue-free'): c.validate_review(review)


def test_config_requires_explicit_supported_selection_and_preserves_legacy():
    from edara.agent.runtime_config import template, validate_config
    from edara.agent.research_work_policy import FULL_POLICY
    from edara.agent.proposal_consumer import JOINT
    value = template('proposal-prefix')
    value['network']['mode'] = 'offline'
    assert 'proposal_rubrics' not in validate_config(value)
    value['proposal_rubrics'] = r.configuration()
    with pytest.raises(StateStoreError, match='full-input'): validate_config(value)
    value.update(work_policy=deepcopy(FULL_POLICY), proposal_consumer=JOINT)
    assert validate_config(value)['proposal_rubrics'] == r.configuration()
    from edara.agent.runtime import skill_specs
    versions = {s['capability_id']: s['skill_version'] for s in skill_specs(value)}
    assert versions['proposal.hypothesis.compose'] == 'v2'
    assert versions['proposal.method.design'] == 'v3'
    assert versions['science.define'] == versions['science.review'] == 'v4'
    assert versions['science.respond'] == 'v2'
    assert versions['proposal.experiment.design'] == 'v17'
    assert versions['proposal.design.revise'] == 'v13'
    assert versions['proposal.design.review'] == 'v6'
    generated = template('proposal-prefix', proposal_rubrics=True)
    generated['network']['mode'] = 'offline'
    assert validate_config(generated)['proposal_rubrics'] == r.configuration()
    with pytest.raises(StateStoreError): template('evidence-prefix', proposal_rubrics=True)


def test_dialogue_uses_frozen_ratings_and_cannot_refresh_round_allowance(monkeypatch):
    from types import SimpleNamespace
    from edara.agent import scientific_dialogue as d
    from edara.agent.scientific_dialogue_skills import messages
    from test_scientific_dialogue import issue, sources, verdict, state
    original = dict(issue(), criterion_id='att-02', required_change='Explain the finite contrast.')
    current = dict(original, message='Reworded.', criterion_id='ana-01')
    assert d.issue_id(original) == d.issue_id(current)
    values = sources()
    payload = dict(verdict(), ratings=ratings())
    d.validate_payload('science.adjudicate', payload, values, values['definition'], [original], rubrics=True)
    blocked = deepcopy(payload)
    blocked['issues'] = [current]
    with pytest.raises(StateStoreError):
        d.validate_payload('science.adjudicate', blocked, values, values['definition'], [original], rubrics=True)
    malformed = dict(payload, issues=None)
    with pytest.raises(StateStoreError, match='list'):
        d.validate_payload('science.adjudicate', malformed, values, values['definition'], [original], rubrics=True)
    assert d.next_capability(state(3, 'science.clarify', dict(outcome='continue', no_progress=False))) == 'science.adjudicate'
    _, basis, _ = fixture()
    data = dict(schema_version=d.INPUT_V2, round_index=3, reopens=None)
    for cap in d.CAPABILITIES:
        body = json.loads(messages(cap, data, basis, values['definition'], {'issues':[original]},
            values, [], [original])['prompt'])
        assert body['proposal_rubrics'] == basis['proposal_rubrics']
        assert body['author_alignments'] == basis['author_alignments']
        assert ('ratings' in body['output_contract']) == (cap != 'science.respond')
