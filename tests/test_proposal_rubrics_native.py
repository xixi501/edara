"""Synthetic native Rubrics workflow; actual journal responses and state replay."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace


def test_native_rubrics_author_science_parts_review_and_offline_replay(tmp_path, monkeypatch, request):
    run_native_rubrics(tmp_path, monkeypatch, request)


def run_native_rubrics(tmp_path, monkeypatch, request, *, extension=None, seed=None):
    import api_research_fixture as base
    import development_loop_fixture as fixture
    from budget_fixture import _policy
    from test_unified_capacity import profile_for_authorization
    from test_agent_native_proposal import advance_to
    from test_proposal_rubrics import rows
    from test_proposal_rubrics_science import ratings
    from test_scientific_feasibility import definition
    from test_staged_review import unit, final
    from edara.agent import proposal_rubrics as rubrics, scientific_authority, scientific_dialogue
    from edara.agent.campaign_budget import create_usd_campaign, CampaignLedger
    from edara.agent.campaign_pricing import amend_usd_quota_policy
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.model_budget_state import authorized_models
    from edara.agent.native_proposal_state import NativeEvidenceBindSkill
    from edara.agent.proposal_skills import ProposalDesignCapabilityPack
    from edara.agent.scientific_skills import ScientificSkill, DEFINITION_CONTRACT
    from edara.agent.scientific_dialogue_skills import DialogueSkill
    from edara.agent.subject_api import subject_api_ports
    from edara.agent.execution_preflight import frozen_subject_config
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.proposal_parts_v5 import decode_inputs
    frozen = rubrics.configuration()
    binding = None
    initialize = base.initialize_task

    def configure(store, root):
        nonlocal binding
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        pricing = _policy(max_cost=20000000)
        proto = pricing['pricing'][0]
        proto.update(input_microusd_per_million_tokens=120000, output_microusd_per_million_tokens=400000)
        pricing['pricing'] = [dict(proto, model=r['identity']['model_id'],
            response_model_aliases=[r['identity']['model_id']], base_url=r['base_url'])
            for r in authorized_models(auth).values()]
        binding = create_usd_campaign(tmp_path/'campaign', policy=pricing, scope_limits_microusd={})
        amend_usd_quota_policy(binding, expected_receipt_sha256=hashlib.sha256(
            (tmp_path/'campaign'/'research.json').read_bytes()).hexdigest(), reason='Synthetic native Rubrics fixture.')
        config.update(proposal_rubrics=frozen, campaign=binding, billing_policy=pricing,
            model_capacity=profile_for_authorization(auth), roles={'scientific_reviewer':{'parameters':dict(
                max_tokens=32768, temperature=0, response_format_json=True, request_options={})}})
        root['allowed_capabilities'] = sorted(set(root['allowed_capabilities']) |
            set(scientific_authority.CAPABILITIES) | set(scientific_dialogue.CAPABILITIES))
        if extension is not None:
            extension.configure(config, root, auth, store)
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)

    monkeypatch.setattr(base, 'initialize_task', configure)
    if seed is not None:
        import shutil
        shutil.copytree(seed, tmp_path/'run')
        codecs = tuple({(c.kind,c.schema):c for c in (*base.CODECS,*base.native.CODECS)}.values())
        opened = base.AgentStateStoreV2.open(tmp_path/'run', codecs=codecs, validators=base.VALIDATORS,
            writable=True, audit_on_open=False)
    else:
        opened = base.open_store(tmp_path/'run')
    with opened as store:
        if seed is not None:
            root = store.view().get('task','root')
            config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
            binding = config['campaign']
            extension.config = config
        loop, policy, subject, transports = fixture.setup(store, tmp_path/'unused', monkeypatch, full=True, joint=True,
            target='exploratory-experiment' if extension is not None else 'proposal-prefix', initialize_task=seed is None)
        request.addfinalizer(loop.research_context.close)
        ledger = CampaignLedger(binding, scope_id=store.run_id)
        request.addfinalizer(ledger.close)
        policy.transport.ledger = ledger
        loop._boundary_budget_ledger = lambda: ledger
        original_decision = policy.transport.decision_transform
        def allocate(view, action, value):
            value = original_decision(view, action, value)
            if value.get('experiment_commitment'):
                value['experiment_commitment']['collection_cost_limit_microusd'] = 10000
            return value
        policy.transport.decision_transform = allocate
        old = loop.registry.resolve('proposal.method.design')
        proposer = old.proposer
        reviewer = loop.registry.resolve('proposal.design.review').reviewer
        proposer.rubrics, proposer.parts_version = frozen, 'v11'
        reviewer.rubrics, reviewer.review_version = frozen, 'v6'
        catalog = [dict(port=name, identity=value['identity'], limits=value['limits'])
            for name,value in subject_api_ports(frozen_subject_config(store.view()))]
        skills = [NativeEvidenceBindSkill(old.workspace, rubrics=frozen),
            *ProposalDesignCapabilityPack(old.workspace, proposer, reviewer,
                subject_api_catalog=catalog, composite='v11').skills()]
        for cap in scientific_authority.CAPABILITIES + scientific_dialogue.CAPABILITIES:
            port = proposer if cap in {'science.define','science.respond'} else reviewer
            cls = ScientificSkill if cap in scientific_authority.CAPABILITIES else DialogueSkill
            skills.append(cls(old.workspace, cap, model=port.model, identity=port.identity, rubrics=frozen))
        for skill in skills: loop.registry._skills[skill.skill_spec['capability_id']] = skill
        if extension is not None:
            extension.setup(loop, policy, subject, transports, tmp_path, monkeypatch)
        ensure_implementation_binding(store, sources={'fixture':'a'*64},
            skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)], created_at=base.NOW)
        transport = transports[1]
        transport.client = SimpleNamespace(_build_payload=lambda messages, **kw: dict(
            model=transport.identity['model_id'], messages=messages, **kw))
        original_author, original_review = (t.response for t in transports)
        seen = []

        def author(prompt):
            body = json.loads(prompt.split('\n<output_correction>',1)[0])
            op = body['operation']; seen.append(op)
            if op == 'science.define':
                assert body['proposal_rubrics']['rubrics_sha256'] == rubrics.V1_SHA256
                assert set(body['author_alignments']) == {'hypothesis','method'}
                d = definition()
                d['parameters'] = {'mechanism':dict(value=body['sources']['method']['mechanism'],
                    bindings=[dict(source='method', path='/mechanism')])}
                payload = {k:d[k] for k in DEFINITION_CONTRACT}
                return extension.author(body, payload) if extension is not None else payload
            payload = original_author(prompt)
            if extension is not None:
                payload = extension.author(body, payload)
            if op in {'compose_hypothesis','expand_rival','design_method'} or op.startswith('proposal.composition.'):
                alignment = rows()
                if op.startswith('proposal.composition.'):
                    logical = decode_inputs(body['inputs'])
                    assert body['scientific_definitions'][0]['author_alignments']
                    kind = logical['composition']['node_id'].split('/')[0]
                    path = {'core':'/research_question','analysis':'/analysis_plan','execution':'/resource_requirements',
                        'protocol':'/protocol','items':'/items/0','procedures':'/procedures/0'}[kind]
                else:
                    path = '/mechanism'
                for row in alignment: row['paths'] = [path]
                return dict(payload=payload, alignment=alignment)
            return payload

        def review(prompt):
            body = json.loads(prompt.split('\n<output_correction>',1)[0])
            op = body['operation']; seen.append(op)
            if op == 'science.review':
                return dict(outcome='pass', issues=[], rationale='Synthetic finite description is identifiable.', ratings=ratings())
            if op == 'proposal.review.staged':
                packet = body['inputs']; materials = packet['materials']
                assert body['output_contract_version'] == 'edara.staged-review-output/v4'
                assert set(packet['author_coverage']) == {'candidate','method','experiment'}
                phase = packet['review_composition']['node_id']
                if phase == 'final':
                    value = final(packet['question_reviews'])
                    value.update(finding_dispositions=[], limitation_dispositions=[], comment_dispositions=[], final_limitations=[])
                else:
                    value = unit(materials, packet['questions'][0])
                    value.update(finding_dispositions=[], limitations=[], comments=[])
                return dict(value, ratings=ratings())
            return original_review(prompt)

        monkeypatch.setattr(transports[0], 'response', author)
        monkeypatch.setattr(transports[1], 'response', review)
        if seed is not None:
            # Preserve the exact failed synthetic history and its campaign;
            # only attach corrected ports and continue the pending operation.
            retained = dict(store.view().references('model_calls'))
            if (loop.status()['status'] == 'paused'
                    and loop.status()['reason_code'] != 'first_result_decision_saved'):
                loop.resume(created_at=base.NOW, verify=False)
            extension.finish(loop, policy, subject, transports)
            assert all(store.view().reference('model_calls', k) == ref for k,ref in retained.items())
            sends = [t.sends for t in transports]
            for t in transports:
                monkeypatch.setattr(t, 'obtain', lambda *a: (_ for _ in ()).throw(AssertionError('Replay must be offline.')))
            assert store.verify()['verdict'] == 'passed'
            assert [t.sends for t in transports] == sends
            return
        advance_to(loop, policy, 'proposal.method.design')
        from edara.agent.cooperative_pause import PauseRequested
        obtain = transports[0].obtain
        interrupted = []
        def received_pause(call_id):
            answer = obtain(call_id)
            if not interrupted:
                interrupted.append(call_id)
                raise PauseRequested()
            return answer
        monkeypatch.setattr(transports[0], 'obtain', received_pause)
        loop.step(created_at=base.NOW, policy_model=policy)
        assert loop.status()['status'] == 'paused'
        sent = transports[0].sends
        loop.resume(created_at=base.NOW, verify=False)
        loop.step(created_at=base.NOW, policy_model=policy)
        assert transports[0].sends == sent
        advance_to(loop, policy, 'proposal.design.review')
        loop.step(created_at=base.NOW, policy_model=policy)
        assert not subject.calls
        schemas = {ref.object_schema for _, ref in store.view().references('research_artifacts')}
        assert {'edara.proposal-evidence-view/v5', rubrics.ALIGNMENT, 'edara.scientific-feasibility-review/v2',
            'edara.proposal-composition/v8', 'edara.proposal-review-dossier/v13', 'edara.proposal-issue-ledger/v3'} <= schemas
        final_execution = read_skill_executions(store.view())[-1]['skill_result']
        assert final_execution['outputs']['accepted'] is True
        assert {'science.define','science.review','proposal.review.staged'} <= set(seen)
        if extension is not None:
            extension.finish(loop, policy, subject, transports)
        sends = [t.sends for t in transports]
        for t in transports:
            monkeypatch.setattr(t, 'obtain', lambda *a: (_ for _ in ()).throw(AssertionError('Replay must be offline.')))
        assert store.verify()['verdict'] == 'passed'
        assert [t.sends for t in transports] == sends
