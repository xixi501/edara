"""Fixed external responses through the real Policy/Dispatcher/Review/Plan tree."""
from copy import deepcopy

import pytest

from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.program_schedule import next_program_obligation
from edara.framework.policy import research_tree as tree
from edara.framework.p1a.db import Database
from edara.framework.research.service import ResearchService
from edara.framework.research.idea_portfolio import FakeIdeaPortfolioClient
from tests.framework.test_research_plan_workflow import CONFIG, prepare_case, PlanWorkflowPolicy
from tests.framework.test_policy_research_loop import TracingDispatcher, decision_for, selection_for, comparison_for
from tests.framework.test_policy_offer_integration import ContrastAuthor, SearchResponse, EvidenceResponse, reviewers
from tests.framework.test_policy_experiments import PlanAuthor


class ComparisonPolicy(PlanWorkflowPolicy):
    def select(self, offers, observation, **kwargs):
        status = observation.get('idea_portfolio') or {}
        if len(status.get('candidates', [])) < 2 or observation['research'].get('current_selection'):
            return super().select(offers, observation, **kwargs)
        self.observations.append(deepcopy(observation))
        obligation = next_program_obligation(observation)
        enabled = [o for o in offers if o['enabled']]
        match = next((o for o in enabled if o['action'] == obligation['action']
                      and o.get('target_version') == obligation.get('target')
                      and (o['action'] != 'focus_candidate' or o['operation'] == 'activate_path')), None)
        assert match, (obligation, [(o['action'], o['operation'], o.get('blocking_reasons')) for o in offers])
        if match['action'] == 'author_artifact' and match.get('target_version') is None:
            task = {'problem_refs': [k for k,v in match['catalog'].items() if v['kind']=='problem'],
                    'evidence_refs': [k for k,v in match['catalog'].items() if v['kind']=='evidence'],
                    'change': 'Develop a third substantive threshold mechanism after both earlier contributions duplicate cited work.',
                    'approach': 'Use the admitted body observations to state a different prediction and decisive test.',
                    'expected_information': 'A bounded third candidate with unknown novelty.',
                    'motivation': {'claim': 'A threshold mechanism remains a prospective research direction.',
                                   'reason': 'Both earlier candidates duplicate cited contributions.',
                                   'rq_refs': [k for k,v in match['catalog'].items() if v['kind']=='rq']}}
        elif match['action'] == 'compare_candidates':
            task = {'purpose': 'Compare supplied contributions without asserting global novelty.',
                    'candidate_refs': [k for k, v in match['catalog'].items() if v['id'] in match['parent_versions']]}
        elif match['action'] == 'select_candidate':
            candidate = next(c for c in observation['candidates'] if c['version_id'] == match['target_version'])
            return selection_for([match], decision_for(observation, 'select_candidate', target=candidate,
                parameters={'comparison': comparison_for(observation['candidates'])}))
        elif match['action'] == 'author_artifact':
            candidate = next(c for c in observation['candidates'] if c['version_id'] == match['target_version'])
            assert any(o['action'] in {'seek_evidence', 'admit_evidence', 'assess_evidence'} for o in enabled)
            # A bounded scientific revision keeps the candidate lineage and changes its test.
            return selection_for([match], decision_for(observation, 'author_artifact', target=candidate,
                artifact_kind='idea', evidence_refs=[e['evidence_id'] for e in candidate['evidence']],
                problem_ids=[p['problem_id'] for p in observation['problems'] if p.get('family_id') in {'topic', next(f['family_id'] for f in observation['families'] if candidate['version_id'] in f['version_ids'])}],
                proposed_change='Specify paired observation units before comparing fixed resource budgets.'))
        elif match['action'] == 'conclude':
            task = {'scope': 'No independently qualified innovation remains in this bounded candidate set.',
                    'alternatives': ['The frozen comparison and bounded independent reviews exhausted the supplied candidates.'],
                    'limitations': ['Fixed offline responses establish engineering behavior only.']}
        else:
            task = {'purpose': 'Follow the saved comparison order and request independent scientific review.'}
        return OfferSelection(offer_id=match['offer_id'], reason='Follow the current bounded comparison obligation.', research_task=task)


@pytest.mark.parametrize('scenario', ['normal', 'startup_v2', 'strict', 'supervised', 'checkpoints', 'unavailable', 'service_unavailable', 'invalid_comparison', 'next_candidate', 'all_rejected', 'third_then_plan', 'all_duplicate', 'exploratory_delivery', 'exploratory_supported'])
def test_comparison_precedes_review_and_first_eligible_candidate_reaches_reviewed_plan(tmp_path, monkeypatch, scenario):
    import json
    unavailable = scenario == 'unavailable'
    exploratory = scenario.startswith('exploratory_')
    def no_network(*args, **kwargs):
        raise AssertionError('Offline acceptance cannot contact external services')
    monkeypatch.setattr('httpx.Client.request', no_network)
    monkeypatch.setattr('httpx.AsyncClient.request', no_network)
    if scenario in {'startup_v2', 'supervised', 'checkpoints'} or exploratory:
        from tests.framework import test_research_plan_workflow as workflow
        from tests.framework.test_policy_offer_integration import BootstrapResponse
        original_bootstrap = workflow.bootstrap
        class StartupV2Response(BootstrapResponse):
            def response(self, request):
                if 'user_topic' in request:
                    result = {'verdict': 'approve', 'reason': 'Future experiments may be designed; current execution is prohibited.'}
                    if exploratory:
                        result['scope_checks'] = [{'duty_ref': key, 'dimension': 'Focused prospective design',
                            'necessity': 'minimum_claim', 'source_refs': ['user_topic'], 'reason': result['reason']}
                            for key in ('scope', 'rq:rq-1')]
                    return result
                legacy = super().response(request)
                value = {key: legacy[key] for key in ('topic', 'query_directions', 'inclusion', 'exclusion', 'min_papers', 'max_papers')} | {
                    'problem_scope': legacy['scope'] + ' Design a future empirical study; do not execute it in this round.',
                    'problem_questions': legacy['research_questions'],
                    'validation_requirements': ['Any comparative claim requires matched budgets and observation units.'],
                    'optional_extensions': [],
                }
                if scenario in {'supervised', 'checkpoints'} or exploratory:
                    value['required_question_indices_by_stage'] = {'idea': [1], 'method': [1, 2], 'proposal': [1, 2]}
                    value['question_requirement_reasons'] = {'2': 'A matched comparison is necessary to interpret the primary claim.'}
                    value['requirement_basis'] = {'scope': {'origin': 'research_focus', 'source_ref': 'user_topic',
                        'quote': '', 'reason': 'A minimal coherent focus for the requested comparison.'}}
                    for i in range(len(value['problem_questions'])):
                        value['requirement_basis'][f'rq:rq-{i+1}'] = {'origin': 'scientific_necessity',
                            'source_ref': 'scope', 'quote': '', 'reason': 'This question makes the selected claim identifiable.'}
                    value['requirement_basis']['validation:val-1'] = {'origin': 'scientific_necessity',
                        'source_ref': 'rq:rq-1', 'quote': '', 'reason': 'Matched units distinguish the proposed explanation.'}
                return value
        def bootstrap_v2(*args, **kwargs):
            kwargs.update(startup_contract_version='startup-contract/v2',
                          idea_portfolio={'protocol': 'candidate-comparison/v2'},
                          planner_factory=lambda db, budget: StartupV2Response(db),
                          audit_factory=lambda db, budget: StartupV2Response(db))
            if scenario in {'supervised', 'checkpoints'}:
                kwargs['idea_portfolio'].update(oversight_protocol='research-design/v1', supervision_protocol='bounded-design/v1')
            if exploratory:
                from edara.framework.topic.scope_audit import CLAIM_BOUND_PROTOCOL
                kwargs['scope_audit_protocol'] = CLAIM_BOUND_PROTOCOL
                kwargs['idea_portfolio'].update(oversight_protocol='research-design/v2', supervision_protocol='bounded-design/v2')
            return original_bootstrap(*args, **kwargs)
        monkeypatch.setattr(workflow, 'bootstrap', bootstrap_v2)
    workspace = prepare_case(tmp_path / 'case', 'comparison-plan')
    db = Database(workspace / 'research.db')
    try:
        config = {**CONFIG, 'idea_portfolio': {'protocol': 'candidate-comparison/v2'}, 'budget_microusd': 100_000}
        if scenario in {'strict', 'supervised', 'checkpoints'}:
            config['idea_portfolio']['oversight_protocol'] = 'research-design/v1'
            if scenario in {'supervised', 'checkpoints'}:
                config['idea_portfolio']['supervision_protocol'] = 'bounded-design/v1'
        if scenario == 'checkpoints':
            config['validation_checkpoints'] = {'protocol': 'research-validation/v1',
                'phases': ['startup_audited', 'first_idea_reviewed', 'final_plan_reviewed']}
        if exploratory:
            config['idea_portfolio'].update(oversight_protocol='research-design/v2',
                                            supervision_protocol='bounded-design/v2')
            if scenario == 'exploratory_delivery':
                config['research_tree'] = {**config['research_tree'], 'completion_target': 'plan_delivered'}
        policy = ComparisonPolicy(trace=[], case_id='comparison')
        class RepairAuthor(ContrastAuthor):
            def response(self, packet):
                if packet.get('target') and packet['materials']:
                    return {**packet['target'], 'falsifier': packet['target']['falsifier'] + ' Check an additional independent contrast.'}
                result = super().response(packet)
                if packet['materials'] and 'third substantive' in packet['task']['proposed_change']:
                    result.update(mechanism='Test a threshold response at a declared boundary.', prediction='The contrast reverses beyond the threshold.', falsifier='No reversal occurs beyond the threshold.')
                return result
        author = RepairAuthor(db)
        suite = reviewers(db, partial_reserve=scenario in {'next_candidate', 'all_rejected', 'exploratory_supported'})
        if exploratory:
            for reviewer in suite:
                original = reviewer.client.response
                def response(request, original=original):
                    result = original(request)
                    packet = request['packet']
                    if 'contribution_novelty' in packet['required_criteria']:
                        finding = result['items']['contribution_novelty']
                        if scenario == 'exploratory_delivery':
                            finding.update(verdict='insufficient', reason='The frozen work does not settle the distinctive prediction.',
                                           required_changes=['Compare the proposed prediction with the nearest documented method.'])
                            if 'artifact_refs' in finding:
                                finding['artifact_refs'] = ['packet:/target/payload/objective']
                        else:
                            finding['evidence_ids'] = [e['evidence_id'] for e in packet['evidence'] if e.get('paper_id')][:1]
                    if (scenario == 'exploratory_supported' and packet['target']['kind'] == 'idea'
                            and 'additional independent contrast' in packet['target']['payload']['falsifier']):
                        result['items']['rq:rq-1'] = {'verdict': 'pass', 'reason': 'The revised test defines paired contrasts.',
                                                     'evidence_ids': [], 'required_changes': []}
                    blockers = []
                    if packet['target']['kind'] == 'idea' and result['items']['rq:rq-1']['verdict'] == 'partial':
                        blockers.append({'criterion': 'rq:rq-1', 'action': 'plan_local',
                            'responsible_version': packet['target']['version_id'], 'affected_fields': ['falsifier'],
                            'conflict_refs': ['packet:/target/payload/falsifier'], 'reason': 'The unit pairing is missing.',
                            'epistemic_status': 'design_requirement', 'verification_stage': 'design'})
                    result['repair_routing'] = {'protocol': 'design-repair-routing/v3', 'blockers': blockers}
                    return result
                reviewer.client.response = response
        if scenario in {'all_rejected', 'all_duplicate'}:
            for reviewer in suite:
                original = reviewer.client.response
                def response(request, original=original):
                    result = original(request)
                    if request['packet']['target']['kind'] == 'idea':
                        result['items']['rq:rq-1'] = {'verdict': 'partial', 'reason': 'The proposed mechanism does not answer the primary question.',
                            'evidence_ids': [], 'required_changes': ['Revise the scientific mechanism and decisive test.']}
                    return result
                reviewer.client.response = response
        def ordered_unknown(packet):
            if scenario == 'service_unavailable':
                from edara.framework.domain.contracts import FrameworkError
                raise FrameworkError('provider_http_error', 'The comparison service is unavailable; no request outcome or billing is pending.')
            from edara.framework.research.candidate_comparison import fixture_unknown_output
            result = fixture_unknown_output(packet)
            if scenario == 'invalid_comparison':
                result['priority'][0]['evidence_refs'] = ['unbound-source']
            cards = {c['candidate_ref']: c for c in packet['candidates']}
            if scenario in {'strict', 'supervised', 'checkpoints'}:
                for item in result['priority']:
                    card = cards[item['candidate_ref']]
                    item.update(novelty_status='contrast_supported', evidence_refs=[card['evidence'][0]['evidence_id']],
                        contribution_refs=[f"candidate:{item['candidate_ref']}/payload/mechanism"],
                        contrast_basis={'covered_by_prior_work':'The reference reports the source condition.',
                            'new_prediction_or_test':'The candidate tests a conditional reversal.',
                            'research_value':'Discriminates the competing explanations.', 'boundary':'Frozen supplied evidence only.'})
            if exploratory:
                for item in result['priority']:
                    item.update(contribution_refs=[f"candidate:{item['candidate_ref']}/payload/mechanism"],
                        contrast_basis={'covered_by_prior_work': 'The supplied source reports the baseline condition.',
                            'new_prediction_or_test': 'Test an interaction under fixed resources.',
                            'research_value': 'Separates the competing mechanisms.',
                            'boundary': 'The literature does not settle the proposed interaction.'})
            if scenario in {'third_then_plan', 'all_duplicate'}:
                for item in result['priority']:
                    card = cards[item['candidate_ref']]
                    if scenario == 'all_duplicate' or len(cards) == 2 or 'threshold response' not in card['payload']['mechanism']:
                        item.update(novelty_status='duplicate', evidence_refs=[card['evidence'][0]['evidence_id']],
                                    contribution_refs=[f"candidate:{item['candidate_ref']}/payload/mechanism"])
            result['priority'].sort(key=lambda item: 0 if 'Vary reserved capacity' in cards[item['candidate_ref']]['payload']['mechanism'] else 1)
            return result
        dispatcher = TracingDispatcher(workspace, mode='fake', scout_search=SearchResponse(),
            p2_clients={'idea': author, 'method': author}, p3_editor=author,
            evidence_assessor=EvidenceResponse(db), reviewers=suite,
            portfolio_reviewer=None if unavailable else FakeIdeaPortfolioClient(db, response_factory=ordered_unknown),
            portfolio_reviewer_descriptor=None if unavailable else {'reviewer_id': 'fixture-comparator', 'model_family': 'independent', 'config_hash': 'fixture'},
            experiment_clients={'experiment_plan': PlanAuthor(db)})
        loop = PolicyLoop(workspace, policy, dispatcher, mode='fake', budget_microusd=100_000,
            execute=True, audit_model=policy, config=config)
        result = loop.run()
        if scenario == 'checkpoints':
            from edara.framework.execution.service import RuntimeService
            runtime = RuntimeService(db.conn)
            for phase in config['validation_checkpoints']['phases']:
                assert result['status'] == 'paused', result
                recorded = db.fetchone("SELECT result_json FROM execution_commands WHERE kind='validation_checkpoint' ORDER BY rowid DESC LIMIT 1")
                assert json.loads(recorded['result_json'])['phase'] == phase
                state = runtime.get_execution(loop.execution_id)
                runtime.control(loop.execution_id, 'resume', expected_control_revision=state['control_revision'],
                    idempotency_key='reviewed-' + phase, reason='Offline checkpoint inspected')
                loop = PolicyLoop(workspace, policy, dispatcher, mode='fake', budget_microusd=100_000,
                    execute=True, audit_model=policy, config=config, run_id=loop.run_id)
                result = loop.run()
        assert result['status'] == ('inconclusive' if scenario in {'all_rejected', 'all_duplicate'} else 'plan_delivered' if scenario == 'exploratory_delivery' else 'plan_reviewed'), result
        from edara.framework.policy.delivery import load
        delivery = load(workspace)
        assert delivery['candidate_comparison']['selected_idea_novelty_status'] == ('contrast_supported' if scenario in {'strict', 'supervised', 'checkpoints'} else 'unconfirmed')
        assert len(delivery['candidate_comparison']['status']['candidates']) == (3 if scenario in {'third_then_plan', 'all_duplicate'} else 2)
        assert all(r['verification']['valid'] for r in delivery['candidate_comparison']['records'])
        assert bool(delivery['qualified_plan_version_ids']) == (scenario not in {'all_rejected', 'all_duplicate', 'exploratory_delivery'})
        actions = dispatcher.dispatched
        comparison_index = next(i for i, d in enumerate(actions) if d['action'] == 'compare_candidates')
        review_indices = [i for i, d in enumerate(actions) if d['action'] == 'review_version']
        if scenario == 'all_duplicate':
            assert not review_indices
        else:
            assert comparison_index < review_indices[0]
        assert sum(d['action'] == 'author_artifact' and d.get('artifact_kind') == 'idea' for d in actions) == (6 if scenario == 'all_rejected' else 4 if scenario == 'next_candidate' else 3 if scenario == 'exploratory_supported' else 3 if scenario in {'third_then_plan', 'all_duplicate'} else 2)
        service = ResearchService(db.conn)
        assert [d['action'] for d in actions[:3]] == ['seek_evidence', 'admit_evidence', 'assess_evidence']
        if scenario == 'startup_v2':
            contract = service.current_contract()['payload']
            assert contract['startup_contract_version'] == 'startup-contract/v2'
            assert contract['required_validation_ids_by_stage']['idea'] == []
            method = next(v for v in service.snapshot()['artifacts'] if v['kind'] == 'method')
            assert 'validation:val-1' in service.review_packet(method['version_id'])['required_criteria']
        ideas = [v for v in service.snapshot()['artifacts'] if v['kind'] == 'idea']
        assert sum(bool(v['eligibility']['review_completed']) for v in ideas) == (2 if scenario in {'next_candidate', 'all_rejected'} else 0 if scenario == 'all_duplicate' else 1)
        state = tree.view(db.conn)
        if scenario in {'all_rejected', 'all_duplicate'}:
            assert service.current_selection() is None
            assert not any(v['kind'] == 'experiment_plan' for v in service.snapshot()['artifacts'])
            return
        plan = service.get_version(state['final_version_id'])
        assert plan['kind'] == 'experiment_plan'
        if exploratory:
            contract = service.current_contract()['payload']
            assert contract['scope_audit_protocol'] == 'minimal-scope-audit/v2'
            assert contract['required_rq_ids_by_stage']['method'] == ['rq-1']
            for version in service.snapshot()['artifacts']:
                packet = service.review_packet(version['version_id'])
                assert not any(key.startswith('validation:') for key in packet['required_criteria'])
            assert service.eligibility(plan['version_id'])['novelty_status'] == (
                'unconfirmed' if scenario == 'exploratory_delivery' else 'contrast_supported')
            assert delivery['plan_delivery_details'][0]['innovation_supported'] == (scenario == 'exploratory_supported')
            if scenario == 'exploratory_delivery':
                assert delivery['delivery_status'] == 'complete_plan_with_limits'
        assert service.eligibility(plan['version_id'])['qualification'] == 'eligible'
        assert service.eligibility(plan['version_id'])['review_completed']
        assert not any(d['action'] == 'review_portfolio' for d in actions)
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='execute_experiment'")['n'] == 0
        if unavailable or scenario in {'service_unavailable', 'invalid_comparison'}:
            import json
            saved = db.fetchone("SELECT result FROM jobs WHERE kind='policy_compare_candidates'")
            assert json.loads(saved['result'])['comparison_status'] == ('contrast_supported' if scenario in {'strict', 'supervised', 'checkpoints'} else 'unconfirmed')
            assert json.loads(saved['result'])['scientific_qualification'] == 'not_assessed'
        else:
            assert db.fetchone('SELECT COUNT(*) n FROM research_candidate_comparisons')['n'] == (3 if scenario == 'next_candidate' else 2 if scenario in {'third_then_plan', 'exploratory_supported'} else 1)
    finally:
        db.close()
