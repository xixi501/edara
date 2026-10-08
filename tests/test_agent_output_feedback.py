"""Actual journal, ports and commits with synthetic responses; no network."""
import base64
import json
from unittest.mock import patch

import pytest
import control_fixture as f
from edara.agent.call_journal import ModelCallJournal
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_transport import NativeResearchJSONModel, DELIVERY_SCHEMA, read_provider_delivery, provider_response_content
from edara.agent.native_policy import NativePolicyModel
from edara.agent.output_feedback import feedbacks
from edara.agent.research_model_ports import DeepSeekEvidenceProposer
from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
from edara.agent.store_v2 import ObjectRef
from edara.agent.turn_state import pending_turn

PARAMETERS = dict(max_tokens=20, temperature=0, json_mode=True, request_options={}, response_format_json=True)
SCOPE = {k:['synthetic scope'] for k in ('objects','tasks','methods','mechanisms','constraints','unknowns','include','exclude')}


def setup(store, *, initialize=False):
    initialize_task = f.initialize_task
    def task_with_repair_budget(store, root):
        from edara.agent.task_state import CAPSULE_SCHEMA
        authorization = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        authorization['roles']['proposer'].update(max_calls=20, max_input_tokens=200000,
            max_output_tokens=10000, request_input_token_bound=40000, request_output_token_bound=80)
        root['budget_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(authorization)).as_dict()
        initialize_task(store,root)
    with patch.object(f,'initialize_task',task_with_repair_budget):
        return f.setup(store,initialize=initialize)


class Transport:
    def __init__(self, store, identity, responses):
        self.journal, self.identity, self.responses = ModelCallJournal(store), identity, iter(responses)
        self.ledger, self.sends, self.interrupt = None, 0, False
        self.prompts = []

    def obtain(self, call_id):
        if self.journal.record(call_id)['phase'] not in {'received','committed'}:
            request = self.journal.dispatch(call_id)
            from edara.agent.research_memory import context_query
            prompt = context_query(request)
            self.prompts.append(prompt)
            content = next(self.responses)
            content = content(prompt) if callable(content) else content
            raw = canonical_json_bytes(dict(model=self.identity['model_id'], choices=[dict(message=dict(content=content))],
                usage=dict(prompt_tokens=5,completion_tokens=2,total_tokens=7)))
            self.journal.save_response(call_id, canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,
                provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=None)),
                usage=dict(input_tokens=5,output_tokens=2,total_tokens=7))
            self.sends += 1
            if self.interrupt:
                raise InterruptedError('response saved before scientific commit')
        raw,usage = self.journal.saved_response(call_id)
        payload,_ = read_provider_delivery(raw,model_id=self.identity['model_id'],usage=usage)
        return provider_response_content(payload), usage


def attach_proposer(store, loop, responses, capability=TOPIC_FRAME_CAPABILITY):
    from edara.agent.model_budget_state import read_model_authorization
    transport = Transport(store,read_model_authorization(store.view())['roles']['proposer']['identity'],responses)
    model = NativeResearchJSONModel(transport,role='proposer',context_factory=f.context_factory,parameters=PARAMETERS)
    loop.registry.resolve(capability).proposer = DeepSeekEvidenceProposer(model)
    loop.model_ports = (model,)
    return transport


def choose_repair(prompt):
    view = json.loads(prompt)['policy_view']
    material = next(m for m in view['materials'] if m['description'].startswith('Repair the failed output'))
    intent = {k:v for k,v in view['research_intent'].items() if k not in {'schema_version','intent_id'}}
    return json.dumps(dict(schema_version='edara.agent-skill-selection/v1',capability_id=material['capability_id'],
        reason_code='repair_invalid_fields',material_ids=[material['material_id']],research_intent=intent))


@pytest.mark.parametrize('defect', ['fields', 'json', 'json_extra_bracket', 'legacy_json', 'trailing_notes', 'empty'])
def test_failed_skill_commits_and_policy_selects_new_attempt(tmp_path, monkeypatch, defect):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        bad = {'fields':json.dumps({'wrong_field':'preserve me'}), 'json':'{', 'legacy_json':'{',
               'json_extra_bracket':'{"objects":["synthetic scope"]],"tasks":["synthetic scope"]}',
               'trailing_notes':json.dumps(SCOPE)+'\nExtra unvalidated review notes.', 'empty':'',
               'truncated':'{"objects":[', 'truncated_parseable':json.dumps(SCOPE)}[defect]
        transport = attach_proposer(store,loop,[bad,json.dumps(SCOPE)])
        save = transport.journal.save_response
        def save_output(call_id, raw, *, usage):
            if defect.startswith('truncated') and transport.sends == 0:
                envelope = json.loads(raw)
                response = json.loads(base64.b64decode(envelope['provider_response_base64']))
                response['choices'][0]['finish_reason'] = 'length'
                envelope['provider_response_base64'] = base64.b64encode(canonical_json_bytes(response)).decode()
                raw = canonical_json_bytes(envelope)
            return save(call_id, raw, usage=usage)
        monkeypatch.setattr(transport.journal, 'save_response', save_output)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert pending_turn(store.view()) is None
        values = feedbacks(store.view())
        assert len(values)==1 and values[0]['role']=='proposer'
        first = store.head()
        assert all(store.read_object(ref)['phase']=='committed' for _,ref in store.view().references('model_calls'))
        attempts = [store.read_object(ref) for _,ref in store.view().references('action_attempts')]
        assert attempts[0]['result']['state']=='rejected' and attempts[0]['output_artifacts']==[]
        repair_transport = Transport(store,f.POLICY_IDENTITY,[choose_repair])
        policy = NativePolicyModel(repair_transport,context_factory=f.context_factory,parameters=PARAMETERS)
        from edara.agent.output_correction_context import replay_version, CURRENT
        from contextlib import nullcontext
        with replay_version('historical prompt') if defect == 'legacy_json' else nullcontext():
            loop.step(created_at=f.NOW,policy_model=policy)
            loop.step(created_at=f.NOW,policy_model=policy)
        assert transport.sends==2 and '<output_correction>' in transport.prompts[-1], (loop.status(),feedbacks(store.view()))
        requests = [store.read_object(ref) for _,ref in store.view().references('model_requests')]
        proposer_requests = [r for r in requests if r['model_identity']==transport.identity]
        assert sorted(r['parameters']['max_tokens'] for r in proposer_requests) == (
            [20,40] if defect.startswith('truncated') else [20,20])
        correction = json.loads(transport.prompts[-1].split('<output_correction>\n',1)[1].split('\n</output_correction>',1)[0])
        if defect == 'fields':
            assert correction['previous_output']=={'wrong_field':'preserve me'}
            assert 'preserve unaffected fields' in correction['instruction']
        else:
            assert 'previous_output' not in correction
        if defect in {'json','json_extra_bracket','legacy_json','trailing_notes'}:
            assert correction['previous_invalid_text']==bad
        else:
            assert 'previous_invalid_text' not in correction
        if defect == 'legacy_json':
            assert 'context_version' not in correction and 'json_syntax_diagnostic' not in correction
        else:
            assert correction['context_version'] == CURRENT
            if defect in {'json','json_extra_bracket','trailing_notes'}:
                from edara.llm.client import parse_json_response
                with pytest.raises(json.JSONDecodeError) as failed:
                    parse_json_response(bad)
                diagnostic = correction['json_syntax_diagnostic']
                assert (diagnostic['pos'],diagnostic['lineno'],diagnostic['colno']) == (
                    failed.value.pos,failed.value.lineno,failed.value.colno)
        assert len(feedbacks(store.view()))==1
        attempts = [store.read_object(ref) for _,ref in store.view().references('action_attempts')]
        assert {a['result']['state'] for a in attempts}=={'rejected','completed'}
        assert len(list(store.view(first).references('action_attempts')))==1
        store.verify()


@pytest.mark.parametrize('after_response', [False, True])
def test_context_overflow_suspends_without_failed_attempt_or_consuming_response(tmp_path, monkeypatch, after_response):
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.research_memory import ContextBudgetExceeded

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, _, _, _ = setup(store, initialize=True)
        skill = loop.registry.resolve(TOPIC_FRAME_CAPABILITY)
        transport = attach_proposer(store, loop, [json.dumps(SCOPE)])
        original = skill.execute

        def overflow(invocation):
            if after_response:
                original(invocation)
            raise ContextBudgetExceeded('Required evidence exceeds the next request bound.')

        monkeypatch.setattr(skill, 'execute', overflow)
        status = loop.step(created_at=f.NOW, policy_model=policy)
        assert status['status'] == 'running'
        assert pending_turn(store.view()) is None
        assert not feedbacks(store.view())
        assert read_skill_executions(store.view()) == []
        assert len(store.view().references('context_plans')) == 1
        assert transport.sends == int(after_response)
        scientific = [store.read_object(ref) for _, ref in store.view().references('model_calls')
            if ':model:proposer:' in store.read_object(ObjectRef.parse(store.read_object(ref)['request_ref']))['operation_id']]
        assert len(scientific) == int(after_response)
        assert all(call['phase'] == 'received' for call in scientific)
        status = loop.step(created_at=f.NOW, policy_model=policy)
        assert status['status'] == 'paused'
        assert status['reason_code'] == 'context_management_blocked'
        assert transport.sends == int(after_response)
        assert store.verify()['verdict'] == 'passed'


def test_program_error_after_model_call_preserves_response_without_paid_repair(tmp_path, monkeypatch):
    from edara.errors import ArtifactValidationError
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        skill = loop.registry.resolve(TOPIC_FRAME_CAPABILITY)
        transport = attach_proposer(store,loop,[json.dumps(SCOPE)])
        original = skill.execute
        attempts = {'count':0}

        def execute(invocation):
            attempts['count'] += 1
            result = original(invocation)
            if attempts['count'] == 1:
                raise ArtifactValidationError('Program invariant failed after output validation.')
            return result

        monkeypatch.setattr(skill, 'execute', execute)
        with pytest.raises(ArtifactValidationError, match='Program invariant'):
            loop.step(created_at=f.NOW,policy_model=policy)
        assert not feedbacks(store.view())
        assert pending_turn(store.view()) is not None
        assert any(store.read_object(ref)['phase'] == 'received'
                   for _, ref in store.view().references('model_calls'))
        loop.step(created_at=f.NOW,policy_model=policy)
        attempts = [store.read_object(ref) for _,ref in store.view().references('action_attempts')]
        assert {item['result']['state'] for item in attempts} == {'completed'}
        assert not feedbacks(store.view())
        assert transport.sends == 1
        store.verify()


@pytest.mark.parametrize('boundary', ['items', 'generated'])
def test_candidate_validation_never_converts_store_failure_to_model_feedback(boundary):
    from types import SimpleNamespace
    from edara.agent.output_feedback import validate_generated, validate_items
    from edara.agent.store_v2 import StateStoreError
    model = SimpleNamespace(call_ids=['saved-response'])
    def invalid_store(*args):
        raise StateStoreError('Committed source is unavailable.')
    with pytest.raises(StateStoreError, match='Committed source'):
        if boundary == 'items':
            validate_items(model, 'items', [{}], invalid_store)
        else:
            validate_generated(model, invalid_store)


def test_policy_invalid_output_returns_feedback_and_stops_unchanged_third(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,_,_,_,_ = setup(store,initialize=True)
        transport = Transport(store,f.POLICY_IDENTITY,['{']*3)
        policy = NativePolicyModel(transport,context_factory=f.context_factory,parameters=PARAMETERS)
        for _ in range(4):
            loop.step(created_at=f.NOW,policy_model=policy)
        assert len(feedbacks(store.view()))==3 and transport.sends==3
        assert 'exact JSON' in transport.prompts[1]
        assert loop.status()['status']=='paused'
        assert pending_turn(store.view()) is None
        store.verify()


def test_saved_invalid_response_recovers_without_resend(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        transport = attach_proposer(store,loop,['{'])
        transport.interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW,policy_model=policy)
        assert transport.sends==1
    with f.open_store(tmp_path) as store:
        loop,policy,_,_,_ = setup(store)
        transport = attach_proposer(store,loop,[])
        loop.step(created_at=f.NOW,policy_model=policy)
        assert transport.sends==0 and len(feedbacks(store.view()))==1
        assert pending_turn(store.view()) is None
        store.verify()


def test_query_repair_retains_valid_item_and_binds_both_responses(tmp_path):
    from test_agent_discovery_planning import advance
    from edara.agent.research_evidence_skills import QUERY_PLAN_CAPABILITY
    from edara.agent.output_composition import effective_payload
    first = dict(text='diffusion correction',purpose='direct_methods',providers=['arxiv'],
                 coverage_targets=['mechanism'],parent_query_id=None)
    second = dict(first,text='diffusion instability',purpose='failure_boundary')
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        advance(loop,policy,QUERY_PLAN_CAPABILITY)
        transport = attach_proposer(store,loop,[json.dumps({'queries':[first,dict(second,providers='arxiv')]}),
            json.dumps({'replacements':{'1':second}})],QUERY_PLAN_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        feedback = feedbacks(store.view())[0]
        assert feedback['accepted']=={'0':first} and set(feedback['errors'])=={'queries.1'}
        repair_transport = Transport(store,f.POLICY_IDENTITY,[choose_repair])
        policy = NativePolicyModel(repair_transport,context_factory=f.context_factory,parameters=PARAMETERS)
        loop.step(created_at=f.NOW,policy_model=policy)
        loop.step(created_at=f.NOW,policy_model=policy)
        compositions = list(store.view().references('output_compositions'))
        assert len(compositions)==1, json.dumps({'status':loop.status(),'feedback':feedbacks(store.view())})
        assert effective_payload(store.view(),compositions[0][0])=={'queries':[first,second]}
        assert transport.sends==2
        assert len(feedbacks(store.view()))==1
        store.verify()


def test_atom_batch_reuses_completed_paper_when_next_paper_needs_repair(tmp_path):
    from test_agent_discovery_planning import advance
    from edara.agent.research_evidence_skills import ATOM_EXTRACT_CAPABILITY
    from research_fixture import FakeAtomProposer
    def raw_atom(prompt):
        base = prompt.split('\n<output_correction>\n')[0]
        chunks = json.loads(base)['source_clauses']
        chosen = chunks[0]
        value = FakeAtomProposer().extract_atoms(candidate={},roles=['core_mechanism'],
            chunks=[dict(chunk_id=chosen['chunk_id'],text=chosen['source_clauses'][0])],max_atoms=1)[0].rows[0]
        value.pop('source_clause');value.pop('mechanism')
        value['source_clause_index']=0
        return value
    def valid(prompt):
        return json.dumps({'atoms':[raw_atom(prompt)]})
    def invalid(prompt):
        return json.dumps({'atoms':[dict(raw_atom(prompt),source_clause_index=999)]})
    def repaired(prompt):
        return json.dumps({'replacements':{'0':raw_atom(prompt)}})
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        advance(loop,policy,ATOM_EXTRACT_CAPABILITY)
        transport = attach_proposer(store,loop,[valid,invalid,repaired,*([valid]*8)],ATOM_EXTRACT_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert transport.sends==2 and len(feedbacks(store.view()))==1
        repair_transport = Transport(store,f.POLICY_IDENTITY,[choose_repair])
        policy = NativePolicyModel(repair_transport,context_factory=f.context_factory,parameters=PARAMETERS)
        loop.step(created_at=f.NOW,policy_model=policy)
        loop.step(created_at=f.NOW,policy_model=policy)
        reuses = list(store.view().references('output_reuses'))
        assert len(reuses)==1, json.dumps(loop.status())
        attempts = [store.read_object(r) for _,r in store.view().references('action_attempts')]
        completed = [a for a in attempts if a['action_type']==ATOM_EXTRACT_CAPABILITY and a['result']['state']=='completed']
        assert len(completed)==1
        result = store.read_object(ObjectRef.parse(completed[0]['source_execution']))['skill_result']
        assert result['usage']['model_calls']==transport.sends-2
        assert len(feedbacks(store.view()))==1
        store.verify()


def test_arxiv_only_is_explicit_at_planning_and_network_boundary():
    from edara.agent.research_providers import LiveLiteratureProvider
    from edara.agent.store_v2 import StateStoreError
    from test_agent_research_ports import _SearchAdapter
    adapter = _SearchAdapter()
    provider = LiveLiteratureProvider(adapter,providers=['arxiv'])
    with pytest.raises(StateStoreError,match='disabled'):
        provider.search('openalex',dict(text='test'))
    assert adapter.calls==[]
    captured = {}
    class Model:
        def call(self,**kwargs):
            captured.update(kwargs)
            return {'queries':[dict(text='diffusion correction',purpose='mechanism',providers=['openalex'],coverage_targets=['mechanism'],parent_query_id=None)]},None,{}
    from edara.errors import ArtifactValidationError
    with pytest.raises(ArtifactValidationError,match='enabled sources'):
        DeepSeekEvidenceProposer(Model(),providers=['arxiv']).plan_queries(scope={},revision=1,parent_plan=None,
            evidence_gap=None,revision_source=None,prior_model_failure=None)
    assert 'openalex' not in captured['prompt'] and 'arxiv' in captured['prompt']


@pytest.mark.parametrize('defect',['invalid_field','missing_item'])
def test_partial_reviewer_repair_creates_evidence_from_audited_composition(tmp_path,defect):
    from edara.agent.research_evidence_skills import EVIDENCE_RELATION_CAPABILITY
    from edara.agent.research_model_ports import GLMEvidenceReviewer
    from edara.agent.evidence_state import read_evidence
    from edara.agent.model_budget_state import read_model_authorization
    def assessments(prompt):
        base = prompt.split('\n<output_correction>\n')[0]
        pairs = json.loads(base)['pairs']
        return [dict(target_atom_id=p['target_atom']['atom_id'],statement_sha256=p['statement']['statement_sha256'],
            requested_need=p['requested_need'], relation=p['expected_relation'],status='accepted',
            quote_location_accurate=True, proposition_supported=True,
            condition_mechanism_sufficient=True, cross_sentence_complete=True,
            reason_code='synthetic_source_support') for p in pairs]
    def invalid(prompt):
        rows = assessments(prompt)
        assert len(rows)>1
        if defect=='invalid_field':
            rows[-1]['cross_sentence_complete']='true'
        else:
            rows.pop()
        return json.dumps(dict(relations=rows))
    def repaired(prompt):
        rows = assessments(prompt)
        assert 'research_intent' not in prompt.split('<output_correction>\n',1)[1].split('\n</output_correction>',1)[0]
        return json.dumps(dict(replacements={str(len(rows)-1):rows[-1]}))
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        for _ in range(90):
            turn = pending_turn(store.view()) or loop.select_next(created_at=f.NOW,policy_model=policy)
            if turn['selected_action']['action_type']=='execute_skill' and turn['selected_action']['capability_id']==EVIDENCE_RELATION_CAPABILITY:
                break
            loop.step(created_at=f.NOW,policy_model=policy)
        else:
            pytest.fail('Synthetic research did not reach relation review')
        identity = read_model_authorization(store.view())['roles']['scientific_reviewer']['identity']
        transport = Transport(store,identity,[invalid,repaired])
        model = NativeResearchJSONModel(transport,role='scientific_reviewer',context_factory=f.context_factory,parameters=PARAMETERS)
        loop.registry.resolve(EVIDENCE_RELATION_CAPABILITY).reviewer = GLMEvidenceReviewer(model)
        loop.model_ports = (model,)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert not read_evidence(store.view()) and len(feedbacks(store.view()))==1
        policy = NativePolicyModel(Transport(store,f.POLICY_IDENTITY,[choose_repair]),context_factory=f.context_factory,parameters=PARAMETERS)
        loop.step(created_at=f.NOW,policy_model=policy)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert read_evidence(store.view()) and transport.sends==2
        assert len(store.view().references('output_compositions'))==1
        store.verify()


def test_failure_feedback_cannot_be_omitted_from_call_consumption(tmp_path,monkeypatch):
    from edara.agent.store_v2 import StateStoreError
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        transport = attach_proposer(store,loop,['{'])
        loop.select_next(created_at=f.NOW,policy_model=policy)
        commit = ModelCallJournal.commit_science
        def omit(self,calls,updates,**kwargs):
            return commit(self,calls,tuple(u for u in updates if u.collection!='output_feedback'),**kwargs)
        with monkeypatch.context() as scoped:
            scoped.setattr(ModelCallJournal,'commit_science',omit)
            with pytest.raises(StateStoreError,match='Diagnostic receipt'):
                loop.execute_pending(created_at=f.NOW)
        assert not store.view().references('action_attempts') and pending_turn(store.view()) is not None
        loop.execute_pending(created_at=f.NOW)
        assert transport.sends==1 and len(feedbacks(store.view()))==1
        store.verify()


@pytest.mark.parametrize('content', ['', '{"objects":[]'])
def test_known_bad_response_is_consumed_but_never_a_scientific_result(tmp_path,content):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        transport = attach_proposer(store,loop,[content])
        loop.step(created_at=f.NOW,policy_model=policy)
        assert transport.sends==1 and len(feedbacks(store.view()))==1
        assert not store.view().references('evidence') and pending_turn(store.view()) is None
        assert all(store.read_object(r)['phase']=='committed' for _,r in store.view().references('model_calls'))
        store.verify()


@pytest.mark.parametrize('keys,expected', [(['a','b','c'],1), (['a','a','a'],3)])
def test_failures_count_only_the_same_operation_and_frozen_inputs(keys,expected,monkeypatch):
    from types import SimpleNamespace
    from edara.agent import output_feedback as module
    values=[]
    for index,key in enumerate(keys):
        values.append({'semantic_key':key,'capability_id':'analysis.primary.generate',
            'candidate_source_call_id':str(index),'source_state_ref':{'sequence':index},'errors':{'response':f'different error {index}'}})
    view=SimpleNamespace()
    monkeypatch.setattr(module,'feedbacks',lambda view:values)
    assert module.same_failure_count(view,values[-1])==expected


def test_failure_identity_changes_with_skill_implementation_and_input_version():
    from types import SimpleNamespace
    from edara.agent.output_feedback import research_failure_key
    view = SimpleNamespace(reference=lambda *_: None)
    def key(version, source):
        return research_failure_key(view, 'analysis.primary.generate', 'proposer',
            {'analysis_plan_sha256': source}, skill_spec_sha256=version)
    assert key('a' * 64, 'b' * 64) != key('c' * 64, 'b' * 64)
    assert key('a' * 64, 'b' * 64) != key('a' * 64, 'd' * 64)


def test_failure_identity_preserves_changes_to_research_question():
    from copy import deepcopy
    from types import SimpleNamespace
    from edara.agent.output_feedback import research_failure_key
    request = dict(material_ids=['paper-a'], source_materials={}, research_intent=dict(
        strategy='boundary_first', question='Which boundary is supported?',
        evidence_goals=['Find a bound'], priorities=['Counterevidence'], uncertainties=['Population']))
    view = SimpleNamespace(reference=lambda collection, key: request if key == 'a'*64 else None,
                           read_object=lambda value: value)
    def key():
        return research_failure_key(view, 'literature.query.plan', 'proposer',
            {'discovery_request_sha256': 'a'*64}, skill_spec_sha256='b'*64)
    original = key()
    for field, value in deepcopy(request['research_intent']).items():
        request['research_intent'][field] = value + ' changed' if isinstance(value, str) else [*value, 'changed']
        assert key() != original, field
        request['research_intent'][field] = value
    request['turn_ref'] = 'another-turn'
    assert key() == original


def test_three_unchanged_skill_errors_remove_identical_repair_option(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,_,_ = setup(store,initialize=True)
        transport = attach_proposer(store,loop,['{']*3)
        loop.step(created_at=f.NOW,policy_model=policy)
        policy = NativePolicyModel(Transport(store,f.POLICY_IDENTITY,[choose_repair]*2),
            context_factory=f.context_factory,parameters=PARAMETERS)
        for _ in range(4):
            loop.step(created_at=f.NOW,policy_model=policy)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert transport.sends==3 and len(feedbacks(store.view()))==3
        assert loop.status()['status']=='paused'
        assert loop.status()['reason_code'] == 'no_legal_action'
        store.verify()


@pytest.mark.parametrize('reason', ['model_output_invalid', 'required_context_exceeds_budget'])
def test_operation_limit_tracks_inputs_implementation_and_success(reason):
    from types import SimpleNamespace
    from edara.agent.output_feedback import exhausted_operation
    view = SimpleNamespace(reference=lambda collection, key: key if collection == 'executions' else None,
                           get=lambda *_: None)
    invocation = dict(invocation_id='next', capability_id='analysis.primary.generate',
                      skill_spec_sha256='a'*64, inputs={'analysis_plan_sha256':'b'*64})
    def attempt(index, **changes):
        call = {**invocation, 'invocation_id': str(index), **changes}
        return dict(skill_invocation=call, skill_result=dict(status='failed', reason_code=reason))
    history = [attempt(i) for i in range(3)]
    if reason == 'required_context_exceeds_budget':
        assert exhausted_operation(view, invocation, history=history) is None
        return
    assert exhausted_operation(view, invocation, history=history[:2]) is None
    assert exhausted_operation(view, invocation, history=history) == '0'
    for changes in ({'inputs': {'analysis_plan_sha256':'c'*64}}, {'skill_spec_sha256':'d'*64}):
        assert exhausted_operation(view, {**invocation, **changes}, history=history) is None
    success = attempt(3)
    success['skill_result'] = dict(status='completed', reason_code='completed')
    assert exhausted_operation(view, invocation, history=[*history, success, attempt(4)]) is None


def test_failed_query_repair_limit_preserves_other_legal_research_actions(tmp_path):
    from test_agent_discovery_planning import advance
    from edara.agent.research_evidence_skills import QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY
    from edara.agent.plan_state import read_plan
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, policy_transport, *_ = setup(store, initialize=True)
        advance(loop, policy, QUERY_PLAN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        policy_transport.choose_action = lambda view, default: next(
            action for action in view['legal_actions'] if action['capability_id'] == QUERY_PLAN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        transport = attach_proposer(store, loop, ['{'] * 3, QUERY_PLAN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        policy_transport.choose_action = lambda view, default: next(
            (action for action in view['legal_actions'] if 'repair:' in action.get('description', '')),
            next((action for action in view['legal_actions']
                  if action['capability_id'] == QUERY_PLAN_CAPABILITY
                  and action['action_type'] == 'execute_skill'), default))
        for _ in range(8):
            if transport.sends == 3:
                break
            loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 3, (loop.status(), feedbacks(store.view()))
        from copy import deepcopy
        from edara.agent.execution_state import read_skill_executions
        from edara.agent.output_feedback import exhausted_selection, exhausted_operation
        history = read_skill_executions(store.view())
        failed = next(entry['skill_invocation'] for entry in history
                      if entry['skill_invocation']['capability_id'] == QUERY_PLAN_CAPABILITY
                      and entry['skill_result']['status'] == 'failed')
        assert exhausted_operation(store.view(), failed) is not None
        source = store.view().get('research_artifacts', failed['inputs']['discovery_request_sha256'])
        turn = store.read_object(ObjectRef.parse(source['turn_ref']))
        fixed = store.read_object(ObjectRef.parse(turn['policy_view_ref']))
        decision = turn['policy_decision']
        before = store.head()
        assert exhausted_selection(store.view(), fixed, decision)
        changed = deepcopy(decision)
        changed['research_intent']['question'] += ' With a different calibration boundary?'
        assert not exhausted_selection(store.view(), fixed, changed)
        assert store.head() == before
        nodes_before = read_plan(store.view())['nodes']
        policy_transport.intent_override = decision['research_intent']
        policy_transport.choose_action = lambda view, default: next(
            action for action in view['legal_actions'] if action['capability_id'] == QUERY_PLAN_CAPABILITY
            and action.get('_material_ids') == decision['material_ids'])
        assert loop.select_next(created_at=f.NOW, policy_model=policy) is None
        assert pending_turn(store.view()) is None
        assert read_plan(store.view())['nodes'] == nodes_before
        policy_failure = next(row for row in feedbacks(store.view()) if row['role'] == 'policy')
        assert policy_failure['role'] == 'policy' and 'selection' in policy_failure['errors']
        assert transport.sends == 3
        policy_transport.intent_override = None
        policy_transport.choose_action = lambda view, default: next(
            action for action in view['legal_actions'] if action['capability_id'] == SEARCH_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()['status'] == 'running'
        assert any(node['capability_id'] == SEARCH_CAPABILITY and node['state'] == 'verified'
                   for node in read_plan(store.view())['nodes'])
        assert transport.sends == 3
        store.verify()


def test_context_pressure_does_not_consume_original_operation_failure_limit():
    from types import SimpleNamespace
    from edara.agent.output_feedback import exhausted_operation
    view = SimpleNamespace(reference=lambda *args: None, get=lambda *args: None)
    invocation = dict(invocation_id="next", capability_id="proposal.design.generate",
                      skill_spec_sha256="a"*64, inputs={"source": "b"*64})
    history = [dict(skill_invocation=invocation,
        skill_result=dict(status="failed", reason_code="context_management_required")) for _ in range(5)]
    assert exhausted_operation(view, invocation, history=history) is None



def test_repeated_repair_option_remains_a_pause_in_parameterized_menu():
    from edara.agent.parameterized_planning import catalogue
    option = dict(
        action_type="pause",
        capability_id="agent.control.pause",
        plan_node_id="failed",
        description=(
            "The same model/output error has occurred three times."
            "\n<node>\n{\"node_id\":\"failed\"}\n</node>"
        ),
    )
    actions, materials = catalogue([option])
    assert len(actions) == 1
    assert actions[0]["action_type"] == "pause"
    assert actions[0]["plan_node_id"] == "failed"
    assert materials == ()


def test_same_failure_count_survives_resume_for_unchanged_inputs(monkeypatch):
    from types import SimpleNamespace
    from edara.agent import output_feedback as module
    values = [
        dict(
            semantic_key="same-materials",
            capability_id="proposal.design.revise",
            source_state_ref=dict(sequence=index),
            errors={"response": "same shape error"},
        )
        for index in (1, 2, 3)
    ]
    control = {
        "status": "running",
        "source_state_ref": {"sequence": 2},
    }
    view = SimpleNamespace(
        get=lambda collection, key: control if (collection, key) == ("run_control", "current") else None
    )
    monkeypatch.setattr(module, "feedbacks", lambda _: values)
    assert module.same_failure_count(view, values[-1]) == 3


def test_current_feedback_excludes_resolved_inputs_but_keeps_history(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.output_feedback import feedback_applicable, repair_choices
    import edara.agent.output_feedback as module
    from edara.agent import execution_state
    original = dict(invocation_id='legacy-failed',plan_node_id='failed',capability_id='analysis.primary.generate',
                    inputs={'analysis_plan_sha256':'1'*64})
    ref = dict(schema_version='edara.agent-object-ref/v2',run_id='r',sha256='4'*64,
               kind='prepared_skill',object_schema='edara.agent-prepared-skill/v2',size_bytes=1)
    feedback = dict(prepared_ref=ref, source_state_ref=dict(sequence=10),
                    feedback_id='failure', capability_id=original['capability_id'], errors={'response':'format'})
    nodes = {'failed':dict(node_id='failed',capability_id=original['capability_id'],state='failed',dependencies=['prefix']),
             'prefix':dict(node_id='prefix',capability_id='prefix',state='verified',dependencies=[]),
             'next':dict(node_id='next',capability_id=original['capability_id'],state='ready',dependencies=['prefix'])}
    view = SimpleNamespace(read_object=lambda _:dict(invocation=original),
                           get=lambda *_:dict(skill_spec=dict(skill_version='v1')))
    history=[]
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda _:history)
    monkeypatch.setattr(module,'feedbacks',lambda _:[feedback])
    monkeypatch.setattr(module,'same_failure_count',lambda *_:0)
    from edara.agent import plan_state
    monkeypatch.setattr(plan_state,'read_plan',lambda _:dict(nodes=list(nodes.values())))
    context=SimpleNamespace(store=SimpleNamespace(view=view))
    assert feedback_applicable(view,feedback,nodes)
    assert len(repair_choices(context))==1  # Another ready node must not hide repair.
    nodes['next']['state']='verified'
    history.append(dict(skill_invocation=dict(plan_node_id='next',capability_id=original['capability_id'],
                        source_state_ref=dict(sequence=12),inputs=dict(original['inputs'])),
                        skill_result=dict(status='completed',outputs=dict(analysis_code_sha256='2'*64))))
    assert not feedback_applicable(view,feedback,nodes)
    assert repair_choices(context)==[]
    assert feedback['errors']=={'response':'format'}
    history[-1]['skill_invocation']['inputs']['analysis_plan_sha256']='3'*64
    assert feedback_applicable(view,feedback,nodes)


def test_proposal_repairs_and_ready_skills_share_policy_menu(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.proposal_kernel import ProposalAgentKernel
    import edara.agent.output_feedback as feedback
    capability='analysis.primary.review'
    failed=dict(node_id='failed',capability_id=capability,state='failed',dependencies=[])
    ready=dict(node_id='ready',capability_id='analysis.independent.generate',state='ready',dependencies=[])
    plan=dict(nodes=[failed,ready],plan_id='p',revision=1)
    action=dict(action_type='execute_skill',capability_id=ready['capability_id'],plan_node_id='ready')
    draft=SimpleNamespace(plan_node_id='ready',execution_mode='reviewer_gate',as_mapping=lambda:dict(action))
    context=SimpleNamespace(plan=plan)
    kernel=ProposalAgentKernel.__new__(ProposalAgentKernel)
    kernel.context=context
    kernel.prepare_revision_turn=lambda _:None
    import edara.agent.direction_feedback as direction
    monkeypatch.setattr(direction, 'prepare_direction_turn', lambda *_:None)
    import edara.agent.research_revision as revision
    monkeypatch.setattr(revision, 'supplementing', lambda _:False)
    context.store = SimpleNamespace(view=SimpleNamespace(get=lambda *_:None))
    kernel.proposal_coordinator=SimpleNamespace(_validate_context=lambda _:None,
        capability_ids={capability,ready['capability_id']},prepare_actions=lambda _:[draft],
        joint_review_choices=lambda _:[], adjudication_choice=lambda _:None,
        research_request_choices=lambda _:[])
    kernel._obligation_sha=lambda _:'0'*64
    import edara.agent.proposal_kernel as module
    monkeypatch.setattr(module,'_proposal_policy_obligations',lambda _:[])
    repair_node=dict(node_id='repair',capability_id=capability,dependencies=[],state='pending')
    option=dict(action_type='propose_plan_delta',capability_id=capability,plan_node_id='repair',
                description='Fix format\n<node>\n'+json.dumps(repair_node)+'\n</node>\n<materials>\n["repair:feedback"]\n</materials>')
    monkeypatch.setattr(feedback,'repair_choices',lambda _:[option])
    prepared=kernel.prepare_turn(plan=plan)
    assert prepared.auto_action is None
    assert {a['capability_id'] for a in prepared.legal_actions}=={capability,ready['capability_id'],'agent.control.pause'}
    assert prepared.materials[0]['binding']['material_ids']==['repair:feedback']
